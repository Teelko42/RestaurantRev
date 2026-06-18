"""Orchestration tests for the OpenAI agent, driven by a fake client.

No network, no API key. The fake client returns scripted Responses output items
(function calls + final structured messages). The PRODUCTION orchestration code
(tool loop, dispatcher, server-authoritative state) runs unchanged.
"""
from __future__ import annotations

import pytest

from app.agent_openai import build_openai_agent
from tests.fixtures import seam_contract as seam
from tests.fixtures.fake_openai import (
    RaisingOpenAIClient,
    ScriptedOpenAIClient,
    final,
    fn_call,
)


def build(db_path, responses=None, on_call=None):
    settings, clock, tools = seam.build_stack(db_path)
    client = ScriptedOpenAIClient(responses=responses, on_call=on_call)
    agent = build_openai_agent(tools, settings, client=client)
    return agent, tools, client, settings


# ---------------------------------------------------------------------------
# Basic conversation
# ---------------------------------------------------------------------------

class TestBasics:
    def test_greeting_no_tool_call(self, tmp_path):
        agent, tools, client, _ = build(
            str(tmp_path / "g.db"),
            [[final("Hello! Welcome to Bella Vista.", intent="help", phase="idle")]],
        )
        r = agent.handle_message("s", "hi")
        assert "Bella Vista" in r["reply"]
        assert r["metadata"]["confirmation_code"] is None
        # exactly one model call, no tools
        assert len(client.calls) == 1
        assert agent.get_state("s")["workflow"] == "ready"

    def test_out_of_order_booking_details_tracked(self, tmp_path):
        agent, tools, client, _ = build(
            str(tmp_path / "ooo.db"),
            [[final("Got it — a party of 5. What date and time?", intent="book", phase="collecting",
                    draft={"party_size": 5})]],
        )
        agent.handle_message("s", "actually it's 5 of us")
        st = agent.get_state("s")
        assert st["intent"] == "book"
        assert st["details"]["party_size"] == 5

    def test_out_of_scope_does_not_mutate(self, tmp_path):
        agent, tools, client, _ = build(
            str(tmp_path / "oos.db"),
            [[final("I can only help with reservations — please call us for the menu.",
                    intent="out_of_scope", phase="idle")]],
        )
        r = agent.handle_message("s", "what's the price of the lasagna?")
        assert r["metadata"]["confirmation_code"] is None
        assert len(client.calls) == 1  # no tool round
        assert agent.get_state("s")["workflow"] == "ready"


# ---------------------------------------------------------------------------
# Booking
# ---------------------------------------------------------------------------

class TestBooking:
    def test_create_reports_actual_code(self, tmp_path):
        agent, tools, client, _ = build(
            str(tmp_path / "c.db"),
            [
                [fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2,
                        "guest_name": "Real Code", "phone": "555-3003", "notes": None})],
                [final("Booked!", intent="book", phase="confirmed")],
            ],
        )
        r = agent.handle_message("s", "book it")
        code = r["metadata"]["confirmation_code"]
        assert code and code.startswith("BV-")
        rec = tools.get_reservation(code)
        assert rec is not None and rec["guest_name"] == "Real Code"
        assert agent.get_state("s")["card"]["type"] == "confirmation"

    def test_special_requests_stored_as_notes(self, tmp_path):
        agent, tools, client, _ = build(
            str(tmp_path / "notes.db"),
            [
                [fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "18:30", "party_size": 2,
                        "guest_name": "Note Taker", "phone": "555-4004",
                        "notes": "anniversary, prefers a quiet table"})],
                [final("Noted your anniversary — booked!", intent="book", phase="confirmed")],
            ],
        )
        r = agent.handle_message("s", "it's our anniversary")
        rec = tools.get_reservation(r["metadata"]["confirmation_code"])
        assert "anniversary" in rec["notes"]

    def test_create_on_full_slot_is_refused_server_side(self, tmp_path):
        """The model cannot bypass availability: a full slot fails at the service."""
        agent, tools, client, _ = build(str(tmp_path / "full.db"))
        seam.saturate_slot(tools, seam.DAY_AFTER, "20:00")
        client._responses = [
            [fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "20:00", "party_size": 4,
                    "guest_name": "Too Late", "phone": "555-5005", "notes": None})],
            [final("I'm sorry, that time just filled up.", intent="book", phase="collecting")],
        ]
        r = agent.handle_message("s", "book 4 at 8pm")
        assert r["metadata"]["confirmation_code"] is None
        # No reservation for that guest was created.
        assert tools.lookup_by_name_and_date("Too Late", seam.DAY_AFTER) == []

    def test_correction_rechecks_availability(self, tmp_path):
        agent, tools, client, _ = build(
            str(tmp_path / "corr.db"),
            [
                [fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
                [final("4 at 7 works. Name and phone?", intent="book", phase="collecting",
                       draft={"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
                # correction turn: re-check with new party size
                [fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "19:00", "party_size": 6})],
                [final("Updated to 6 — still available.", intent="book", phase="collecting",
                       draft={"date": seam.DAY_AFTER, "time": "19:00", "party_size": 6})],
            ],
        )
        agent.handle_message("s", "table for 4 at 7pm day after tomorrow")
        agent.handle_message("s", "actually make it 6")
        st = agent.get_state("s")
        assert st["details"]["party_size"] == 6


# ---------------------------------------------------------------------------
# Availability / alternatives
# ---------------------------------------------------------------------------

class TestAlternatives:
    def test_alternatives_are_real_only(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "alt.db"))
        seam.saturate_slot(tools, seam.DAY_AFTER, "19:00")
        client._responses = [
            [fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
            [final("That time is full — I can offer a couple of nearby times.",
                   intent="book", phase="checking",
                   draft={"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
        ]
        agent.handle_message("s", "4 at 7pm")
        st = agent.get_state("s")
        assert st["card"]["type"] == "alternatives"
        alts = st["card"]["alternatives"]
        assert alts, "expected real alternatives"
        # Each offered alternative must actually be bookable.
        for a in alts:
            assert tools.check_availability(a["date"], a["time"], 4)["available"] is True

    def test_select_offered_alternative(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "selalt.db"))
        seam.saturate_slot(tools, seam.DAY_AFTER, "19:00")
        client._responses = [
            [fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
            [final("Full. How about 6:30 or 7:30?", intent="book", phase="checking",
                   draft={"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
            # guest picks 18:00 -> model checks it (available)
            [fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "18:00", "party_size": 4})],
            [final("6:00 PM it is — name and phone?", intent="book", phase="collecting",
                   draft={"date": seam.DAY_AFTER, "time": "18:00", "party_size": 4})],
        ]
        agent.handle_message("s", "4 at 7pm")
        agent.handle_message("s", "the earlier one")
        st = agent.get_state("s")
        assert st["details"]["time"] == "18:00"
        assert st["card"]["type"] == "availability"


# ---------------------------------------------------------------------------
# Modify
# ---------------------------------------------------------------------------

class TestModify:
    def test_modify_reports_success_after_commit(self, tmp_path):
        agent, tools, client, _ = build(
            str(tmp_path / "mod.db"),
            [
                [fn_call("get_reservation", {"confirmation_code": "BV-DEMO"})],
                [final("Found it. What would you like to change?", intent="modify", phase="modifying")],
                [fn_call("modify_reservation", {"confirmation_code": "BV-DEMO", "date": None,
                        "time": "20:00", "party_size": None, "guest_name": None,
                        "phone": None, "notes": None})],
                [final("Done — moved to 8:00 PM.", intent="modify", phase="confirmed")],
            ],
        )
        agent.handle_message("s", "change my reservation BV-DEMO")
        agent.handle_message("s", "move it to 8pm")
        rec = tools.get_reservation("BV-DEMO")
        assert rec["time"] == "20:00"
        st = agent.get_state("s")
        assert st["card"]["type"] == "modification"

    def test_failed_modify_leaves_original(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "modfail.db"))
        # Saturate 18:00 so moving BV-DEMO there fails.
        seam.saturate_slot(tools, seam.TOMORROW, "18:00")
        original = tools.get_reservation("BV-DEMO")
        client._responses = [
            [fn_call("modify_reservation", {"confirmation_code": "BV-DEMO", "date": None,
                    "time": "18:00", "party_size": None, "guest_name": None,
                    "phone": None, "notes": None})],
            [final("That time isn't available.", intent="modify", phase="modifying")],
        ]
        agent.handle_message("s", "move BV-DEMO to 6pm")
        after = tools.get_reservation("BV-DEMO")
        assert after["time"] == original["time"]  # unchanged


# ---------------------------------------------------------------------------
# Cancellation (orchestrator level)
# ---------------------------------------------------------------------------

class TestCancellation:
    def _cancel_scripts(self):
        return [
            [fn_call("cancel_reservation", {"confirmation_code": "BV-DEMO"})],
            [final("That's Alex Rivera, party of 4. Cancel it?", intent="cancel", phase="cancelling")],
            [fn_call("cancel_reservation", {"confirmation_code": "BV-DEMO"})],
            [final("Cancelled.", intent="cancel", phase="cancelled")],
        ]

    def test_summarize_then_confirm_executes_once(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "can.db"), self._cancel_scripts())
        agent.handle_message("s", "cancel BV-DEMO")
        assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"  # not yet
        assert agent.get_state("s")["card"]["type"] == "cancellation_pending"
        agent.handle_message("s", "yes")
        assert tools.get_reservation("BV-DEMO")["status"] == "cancelled"
        assert agent.get_state("s")["card"]["type"] == "cancellation_done"
        # capacity released
        assert tools.check_availability(seam.TOMORROW, "19:00", 4)["available"] is True

    def test_vague_ack_does_not_cancel(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "vague.db"), [
            [fn_call("cancel_reservation", {"confirmation_code": "BV-DEMO"})],
            [final("Cancel it?", intent="cancel", phase="cancelling")],
            # guest changes topic; even if the model tried to cancel, gate blocks it
            [fn_call("cancel_reservation", {"confirmation_code": "BV-DEMO"})],
            [final("Sure, parking is on 2nd St. Did you still want to cancel?", intent="cancel", phase="cancelling")],
        ])
        agent.handle_message("s", "cancel BV-DEMO")
        agent.handle_message("s", "where do we park?")
        assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"

    def test_lone_yes_without_staging_does_not_cancel(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "loneyes.db"), [
            [fn_call("cancel_reservation", {"confirmation_code": "BV-DEMO"})],
            [final("Please confirm by replying yes.", intent="cancel", phase="cancelling")],
        ])
        # First-ever turn is an affirmative — must still only STAGE, not cancel.
        agent.handle_message("s", "yes cancel BV-DEMO")
        assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"


# ---------------------------------------------------------------------------
# Robustness
# ---------------------------------------------------------------------------

class TestRobustness:
    def test_malformed_tool_args_do_not_crash(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "bad.db"), [
            # invalid arguments (missing required fields / wrong shape)
            [fn_call("create_reservation", {"date": "nope"})],
            [final("Let me re-check those details.", intent="book", phase="collecting")],
        ])
        r = agent.handle_message("s", "book something")
        assert r["reply"]  # produced a safe reply, no crash
        assert r["metadata"]["confirmation_code"] is None

    def test_max_tool_rounds_stops_safely(self, tmp_path):
        settings, clock, tools = seam.build_stack(str(tmp_path / "loop.db"))
        settings.openai_max_tool_rounds = 2
        # Always return a tool call -> would loop forever without the cap.
        client = ScriptedOpenAIClient(on_call=lambda kw: [
            fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2})
        ])
        agent = build_openai_agent(tools, settings, client=client)
        r = agent.handle_message("s", "loop please")
        assert r["reply"]  # safe fallback, not a hang/crash
        assert len(client.calls) == 2  # capped

    def test_duplicate_model_mutation_is_idempotent(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "dup.db"), [
            # two create calls in ONE response (model repetition)
            [
                fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "21:00", "party_size": 2,
                        "guest_name": "Once Only", "phone": "555-6006", "notes": None}, call_id="a"),
                fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "21:00", "party_size": 2,
                        "guest_name": "Once Only", "phone": "555-6006", "notes": None}, call_id="b"),
            ],
            [final("Booked!", intent="book", phase="confirmed")],
        ])
        agent.handle_message("s", "book it")
        found = tools.lookup_by_name_and_date("Once Only", seam.DAY_AFTER)
        assert len(found) == 1

    def test_openai_failure_after_commit_returns_committed_result(self, tmp_path):
        settings, clock, tools = seam.build_stack(str(tmp_path / "postcommit.db"))
        # First create() returns the booking tool call; the SECOND call (to write
        # the final prose) raises — we must NOT retry the mutation.
        delegate = ScriptedOpenAIClient([
            [fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "17:30", "party_size": 2,
                    "guest_name": "Post Commit", "phone": "555-7007", "notes": None})],
        ])
        client = RaisingOpenAIClient(category="timeout", delegate=delegate, fail_on_call=2)
        agent = build_openai_agent(tools, settings, client=client)
        r = agent.handle_message("s", "book it")
        # Deterministic committed reply with the real code.
        found = tools.lookup_by_name_and_date("Post Commit", seam.DAY_AFTER)
        assert len(found) == 1, "exactly one reservation despite the post-commit failure"
        code = found[0]["confirmation_code"]
        assert code in r["reply"]
        assert r["metadata"]["confirmation_code"] == code

    def test_two_sessions_are_isolated(self, tmp_path):
        agent, tools, client, _ = build(str(tmp_path / "iso.db"), on_call=lambda kw: [
            final("How can I help?", intent="help", phase="idle")
        ])
        agent.handle_message("a", "I'd like to book a table for 8 people")
        agent.handle_message("b", "hello")
        sa = agent.get_state("a")
        sb = agent.get_state("b")
        # Sessions hold independent transcripts/state objects.
        assert agent._sessions["a"] is not agent._sessions["b"]
        assert agent._sessions["a"].history != agent._sessions["b"].history
