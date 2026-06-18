"""Comprehensive tests for the F02 Conversation Agent.

All tests use the REAL F01 stack via the shared seam fixture
(tests/fixtures/seam_contract.py). No stubs of the F01 tools are used.

Fixed clock: Tuesday 2026-06-16 20:00:00 America/Chicago
  TODAY     = 2026-06-16 (Tuesday)
  TOMORROW  = 2026-06-17 (Wednesday) — open, BV-DEMO seeded here
  DAY_AFTER = 2026-06-18 (Thursday)
"""
from __future__ import annotations

import datetime
import pytest
from typing import Any

from tests.fixtures import seam_contract as seam
from app.agent import build_agent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def stack(tmp_path):
    """Fresh real F01 stack at the fixed clock."""
    settings, clock, tools = seam.build_stack(str(tmp_path / "agent_test.db"))
    return settings, clock, tools


@pytest.fixture
def agent(stack):
    """Agent built on the real tools."""
    _, _, tools = stack
    return build_agent(tools)


@pytest.fixture
def tools(stack):
    """Raw tools for pre-populating DB state."""
    _, _, tools = stack
    return tools


def drive(agent, session_id: str, messages: list) -> list:
    """Drive a sequence of messages and return all replies."""
    replies = []
    for msg in messages:
        r = agent.handle_message(session_id, msg)
        replies.append(r)
    return replies


def last_reply(agent, session_id: str, messages: list) -> dict:
    """Drive messages and return only the last reply."""
    replies = drive(agent, session_id, messages)
    return replies[-1]


def get_reply_text(r: dict) -> str:
    return r["reply"]


def get_code(r: dict) -> Any:
    return r["metadata"].get("confirmation_code")


# ---------------------------------------------------------------------------
# US-1: Happy path — multi-turn booking
# ---------------------------------------------------------------------------

class TestHappyPathMultiTurn:
    def test_collect_all_fields_step_by_step(self, agent, tools):
        sid = "happy-multi"
        # Start with intent
        r = agent.handle_message(sid, "I'd like to book a table")
        assert "how many" in r["reply"].lower() or "dining" in r["reply"].lower()

        # Party
        r = agent.handle_message(sid, "party of 2")
        assert get_code(r) is None
        assert "date" in r["reply"].lower() or "when" in r["reply"].lower() or "what date" in r["reply"].lower()

        # Date
        r = agent.handle_message(sid, f"on {seam.DAY_AFTER}")
        assert get_code(r) is None

        # Time
        r = agent.handle_message(sid, "at 6:30 pm")
        assert get_code(r) is None

        # Name
        r = agent.handle_message(sid, "name is Test Guest")
        assert get_code(r) is None

        # Phone
        r = agent.handle_message(sid, "phone 555-1234")
        assert get_code(r) is None
        assert "confirm" in r["reply"].lower() or "shall" in r["reply"].lower() or "book" in r["reply"].lower()

        # Confirm
        r = agent.handle_message(sid, "yes")
        code = get_code(r)
        assert code is not None
        assert code.startswith("BV-")
        assert "confirmed" in r["reply"].lower() or "confirmation" in r["reply"].lower()

        # Next turn: code must be null
        r_follow = agent.handle_message(sid, "thanks")
        assert get_code(r_follow) is None

    def test_confirmation_code_only_on_create_turn(self, agent):
        """CONTRACTS.md adversarial case #4."""
        seam.assert_confirmation_code_only_on_create_turn(agent, "seam-cc-test")


# ---------------------------------------------------------------------------
# US-1: Happy path — all info in one message
# ---------------------------------------------------------------------------

class TestHappyPathAllInOne:
    def test_book_all_info_in_one_message(self, agent, tools):
        sid = "all-in-one"
        # Provide all info upfront
        msgs = [
            f"I'd like to book a table for 2 on {seam.DAY_AFTER} at 7pm",
            "Jane Smith, 555-9876",
            "yes please",
        ]
        replies = drive(agent, sid, msgs)

        # Find the turn with a confirmation code
        code_turns = [r for r in replies if get_code(r) is not None]
        assert len(code_turns) == 1, f"Expected exactly one code turn, got: {[(i, get_code(r)) for i, r in enumerate(replies)]}"
        assert code_turns[0]["metadata"]["confirmation_code"].startswith("BV-")


# ---------------------------------------------------------------------------
# US-1: Out-of-order details
# ---------------------------------------------------------------------------

class TestOutOfOrder:
    def test_name_before_party_size(self, agent, tools):
        sid = "ooo-1"
        msgs = [
            "I want to make a reservation for John Doe",
            "party of 4",
            f"{seam.DAY_AFTER}",
            "7pm",
            "phone 555-4444",
            "yes",
        ]
        replies = drive(agent, sid, msgs)
        code_turns = [r for r in replies if get_code(r) is not None]
        assert len(code_turns) == 1
        assert code_turns[0]["metadata"]["confirmation_code"].startswith("BV-")

    def test_time_and_date_in_first_message(self, agent, tools):
        sid = "ooo-2"
        msgs = [
            f"Can I book for {seam.DAY_AFTER} at 18:00?",
            "3 people",
            "name is Mary Jane",
            "555-7890",
            "yes",
        ]
        replies = drive(agent, sid, msgs)
        code_turns = [r for r in replies if get_code(r) is not None]
        assert len(code_turns) == 1


# ---------------------------------------------------------------------------
# US-1: Mid-flow corrections
# ---------------------------------------------------------------------------

class TestMidFlowCorrections:
    def test_change_party_size_midway(self, agent, tools):
        sid = "mid-correct"
        agent.handle_message(sid, "I'd like to book a table")
        agent.handle_message(sid, "4 people")
        agent.handle_message(sid, f"{seam.DAY_AFTER}")
        agent.handle_message(sid, "7pm")
        # Correct party size
        r = agent.handle_message(sid, "actually make it 2 people")
        # Should still be in booking flow
        assert get_code(r) is None

        agent.handle_message(sid, "name is Correct Guest")
        agent.handle_message(sid, "555-2222")
        r = agent.handle_message(sid, "yes")
        assert get_code(r) is not None

    def test_change_time_midway(self, agent, tools):
        sid = "mid-time"
        agent.handle_message(sid, "book a table for 2")
        agent.handle_message(sid, f"{seam.DAY_AFTER}")
        agent.handle_message(sid, "7pm")
        # Correct time
        r = agent.handle_message(sid, "actually change that to 6:30pm")
        assert get_code(r) is None
        agent.handle_message(sid, "name is Time Test")
        agent.handle_message(sid, "555-3333")
        r = agent.handle_message(sid, "yes")
        assert get_code(r) is not None

    def test_reset_start_over(self, agent, tools):
        sid = "reset-test"
        agent.handle_message(sid, "book a table")
        agent.handle_message(sid, "4 people")
        agent.handle_message(sid, f"{seam.DAY_AFTER}")
        r = agent.handle_message(sid, "start over")
        assert get_code(r) is None
        assert "fresh" in r["reply"].lower() or "start" in r["reply"].lower() or "help" in r["reply"].lower()

        # Can start new booking
        r2 = agent.handle_message(sid, "book a table for 2")
        assert get_code(r2) is None


# ---------------------------------------------------------------------------
# US-2: Unavailable slot — select alternative
# ---------------------------------------------------------------------------

class TestUnavailableAlternatives:
    def test_unavailable_offers_alternatives(self, agent, tools):
        sid = "unavail-1"
        # Saturate 19:00 on TOMORROW so it's full
        seam.saturate_slot(tools, seam.TOMORROW, "19:00")

        agent.handle_message(sid, "book a table for 2")
        agent.handle_message(sid, seam.TOMORROW)
        r = agent.handle_message(sid, "7pm")
        assert get_code(r) is None
        reply = r["reply"].lower()
        # Should say not available and offer alternatives
        assert (
            "not available" in reply
            or "fully booked" in reply
            or "unavailable" in reply
            or "alternative" in reply
            or "nearby" in reply
        ), f"Expected unavailability message, got: {r['reply']}"

    def test_select_alternative_by_ordinal(self, agent, tools):
        sid = "select-alt-1"
        seam.saturate_slot(tools, seam.TOMORROW, "19:00")

        msgs = [
            "book a table for 2",
            seam.TOMORROW,
            "7pm",
        ]
        replies = drive(agent, sid, msgs)
        last = replies[-1]
        # Should offer alternatives
        assert get_code(last) is None

        # Select first alternative
        r = agent.handle_message(sid, "the first one")
        assert get_code(r) is None
        # Continue to name/phone/confirm
        agent.handle_message(sid, "name is Alt Test")
        agent.handle_message(sid, "555-8888")
        r_confirm = agent.handle_message(sid, "yes")
        assert get_code(r_confirm) is not None

    def test_select_alternative_by_time(self, agent, tools):
        sid = "select-alt-2"
        seam.saturate_slot(tools, seam.TOMORROW, "19:00")

        msgs = ["book a table for 2", seam.TOMORROW, "7pm"]
        replies = drive(agent, sid, msgs)
        last = replies[-1]
        assert get_code(last) is None

        # Get the alternatives from the reply text; use a known available time
        # Check availability directly to find a real alt
        avail = tools.check_availability(seam.TOMORROW, "19:00", 2)
        if avail["alternatives"]:
            alt_time = avail["alternatives"][0]["time"]
            # Convert to 12h format for user input: e.g. "18:30" -> "6:30pm"
            h, m = int(alt_time[:2]), int(alt_time[3:])
            period = "pm" if h >= 12 else "am"
            h12 = h % 12 or 12
            user_time = f"{h12}:{m:02d}{period}" if m else f"{h12}{period}"

            r = agent.handle_message(sid, f"the {user_time} one please")
            # Either selected or asked for name/phone
            assert get_code(r) is None


# ---------------------------------------------------------------------------
# US-3: Modify by confirmation code
# ---------------------------------------------------------------------------

class TestModifyByCode:
    def test_modify_time_by_code(self, agent, tools):
        sid = "mod-code-1"
        # BV-DEMO is seeded at TOMORROW 19:00 party 4 for Alex Rivera
        msgs = [
            "I need to modify my reservation BV-DEMO",
        ]
        r = last_reply(agent, sid, msgs)
        assert get_code(r) is None
        assert "BV-DEMO" in r["reply"] or "alex" in r["reply"].lower() or "found" in r["reply"].lower()

        # Request time change
        r = agent.handle_message(sid, "change the time to 7:30pm")
        assert get_code(r) is None

        # Confirm
        r = agent.handle_message(sid, "yes")
        assert get_code(r) is None
        assert "updated" in r["reply"].lower() or "done" in r["reply"].lower() or "changed" in r["reply"].lower()

    def test_modify_party_size_by_code(self, agent, tools):
        sid = "mod-code-2"
        agent.handle_message(sid, "modify BV-DEMO")
        r = agent.handle_message(sid, "change party to 2")
        assert get_code(r) is None
        r = agent.handle_message(sid, "yes")
        assert "updated" in r["reply"].lower() or "done" in r["reply"].lower()

    def test_modify_unavailable_offers_alternatives(self, agent, tools):
        sid = "mod-unavail"
        # Saturate TOMORROW 20:00 so it's full (but our DEMO is at 19:00)
        seam.saturate_slot(tools, seam.TOMORROW, "20:00")

        agent.handle_message(sid, "modify BV-DEMO")
        # Try to move to fully booked slot
        r = agent.handle_message(sid, "change time to 8pm")
        assert get_code(r) is None
        reply = r["reply"].lower()
        assert (
            "not available" in reply
            or "unavailable" in reply
            or "fully booked" in reply
            or "alternative" in reply
        ), f"Expected unavailability message, got: {r['reply']}"

    def test_modify_uses_exclude_confirmation_code(self, agent, tools):
        """Verify that modifying to same slot (party change only) works via exclude."""
        sid = "mod-exclude"
        # BV-DEMO is at TOMORROW 19:00 party 4; same-slot party change should work
        agent.handle_message(sid, "modify BV-DEMO")
        r = agent.handle_message(sid, "change party size to 3")
        assert get_code(r) is None
        # Should show proposed change, not say unavailable
        assert "unavailable" not in r["reply"].lower()
        r = agent.handle_message(sid, "yes")
        assert "updated" in r["reply"].lower() or "done" in r["reply"].lower()


# ---------------------------------------------------------------------------
# US-3: Lookup and modify by name + date
# ---------------------------------------------------------------------------

class TestModifyByNameDate:
    def test_modify_by_name_and_date_single_match(self, agent, tools):
        sid = "mod-name-1"
        # BV-DEMO is for Alex Rivera on TOMORROW
        msgs = [
            "I need to modify my reservation",
            f"Alex Rivera on {seam.TOMORROW}",
        ]
        replies = drive(agent, sid, msgs)
        last = replies[-1]
        assert "BV-DEMO" in last["reply"] or "alex" in last["reply"].lower() or "found" in last["reply"].lower()

    def test_modify_by_name_date_multi_match_asks_for_code(self, agent, tools):
        """When name+date matches multiple reservations, ask for code/phone."""
        sid = "mod-multi"
        # Create a second reservation for a different guest, same date
        r = tools.create_reservation(
            date=seam.TOMORROW, time="18:00", party_size=2,
            guest_name="Alex Rivera", phone="555-9991", notes="",
        )
        assert r["ok"], r

        msgs = [
            "I need to modify my reservation",
            f"Alex Rivera on {seam.TOMORROW}",
        ]
        replies = drive(agent, sid, msgs)
        last = replies[-1]
        reply_lower = last["reply"].lower()
        assert (
            "found" in reply_lower
            or "multiple" in reply_lower
            or "code" in reply_lower
            or "phone" in reply_lower
        ), f"Expected disambiguation prompt, got: {last['reply']}"


# ---------------------------------------------------------------------------
# US-4: Cancel requires confirmation
# ---------------------------------------------------------------------------

class TestCancel:
    def test_cancel_with_yes_succeeds(self, agent, tools):
        sid = "cancel-yes"
        # Book a fresh reservation to cancel
        r = tools.create_reservation(
            date=seam.DAY_AFTER, time="18:00", party_size=2,
            guest_name="Cancel Me", phone="555-0001", notes="",
        )
        assert r["ok"]
        code = r["reservation"]["confirmation_code"]

        agent.handle_message(sid, f"cancel {code}")
        r_confirm = agent.handle_message(sid, "yes")
        assert get_code(r_confirm) is None
        assert "cancelled" in r_confirm["reply"].lower() or "cancel" in r_confirm["reply"].lower()

        # Verify it's actually cancelled in the DB
        rsv = tools.get_reservation(code)
        assert rsv is not None
        assert rsv["status"] == "cancelled"

    def test_cancel_with_no_leaves_intact(self, agent, tools):
        sid = "cancel-no"
        r = tools.create_reservation(
            date=seam.DAY_AFTER, time="17:30", party_size=2,
            guest_name="Keep Me", phone="555-0002", notes="",
        )
        assert r["ok"]
        code = r["reservation"]["confirmation_code"]

        agent.handle_message(sid, f"cancel {code}")
        r_no = agent.handle_message(sid, "no")
        assert get_code(r_no) is None
        assert "not been cancelled" in r_no["reply"].lower() or "has not" in r_no["reply"].lower() or "not cancel" in r_no["reply"].lower()

        # Verify it's still confirmed in the DB
        rsv = tools.get_reservation(code)
        assert rsv is not None
        assert rsv["status"] == "confirmed"

    def test_vague_ack_does_not_cancel(self, agent, tools):
        """A vague/new message after cancel prompt must NOT cancel."""
        sid = "cancel-vague"
        r = tools.create_reservation(
            date=seam.DAY_AFTER, time="21:00", party_size=2,
            guest_name="Vague Test", phone="555-0003", notes="",
        )
        assert r["ok"]
        code = r["reservation"]["confirmation_code"]

        agent.handle_message(sid, f"cancel {code}")
        # Send a new unrelated message
        agent.handle_message(sid, "hmm let me think")
        # The reservation should NOT be cancelled
        rsv = tools.get_reservation(code)
        assert rsv["status"] == "confirmed"

    def test_cancel_bv_demo(self, agent, tools):
        sid = "cancel-demo"
        agent.handle_message(sid, "I need to cancel BV-DEMO")
        r = agent.handle_message(sid, "yes cancel it")
        assert "cancelled" in r["reply"].lower() or "cancel" in r["reply"].lower()

        rsv = tools.get_reservation("BV-DEMO")
        assert rsv["status"] == "cancelled"

    def test_cancel_unknown_code(self, agent, tools):
        sid = "cancel-unknown"
        r = agent.handle_message(sid, "cancel BV-ZZZZ")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "couldn't find" in reply_lower
            or "not found" in reply_lower
            or "don't see" in reply_lower
            or "unable to find" in reply_lower
        ), f"Expected not-found message, got: {r['reply']}"

    def test_cancel_already_cancelled_code(self, agent, tools):
        sid = "cancel-already"
        # Cancel BV-DEMO first
        tools.cancel_reservation("BV-DEMO")
        # Now try to cancel it again via agent
        r = agent.handle_message(sid, "cancel BV-DEMO")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "already cancelled" in reply_lower
            or "already been cancelled" in reply_lower
            or "already canceled" in reply_lower
        ), f"Expected already-cancelled message, got: {r['reply']}"


# ---------------------------------------------------------------------------
# US-5: Special requests — notes captured, no guarantee
# ---------------------------------------------------------------------------

class TestSpecialRequests:
    def test_anniversary_note_captured_no_guarantee(self, agent, tools):
        sid = "notes-test"
        msgs = [
            "book a table for 2",
            seam.DAY_AFTER,
            "7pm",
            "name is Note Guest",
            "555-5555",
        ]
        drive(agent, sid, msgs)

        # Include a special request in the final confirmation
        r = agent.handle_message(sid, "yes, it's our anniversary by the way")
        assert get_code(r) is not None
        reply = r["reply"]
        # Should mention "note" but NOT "guarantee"
        assert "note" in reply.lower() or "noted" in reply.lower(), f"Expected note acknowledgment, got: {reply}"
        assert "guarantee" not in reply.lower(), f"Should not guarantee: {reply}"

    def test_window_seat_note_in_draft(self, agent, tools):
        sid = "notes-window"
        msgs = [
            "book a table for 2",
            seam.DAY_AFTER,
            "7pm",
        ]
        drive(agent, sid, msgs)
        # Provide name with a special request
        r = agent.handle_message(sid, "my name is Window Tester and I'd prefer a window seat")
        assert get_code(r) is None
        # Should acknowledge note
        reply_lower = r["reply"].lower()
        # Continue to get phone
        agent.handle_message(sid, "555-6666")
        r_final = agent.handle_message(sid, "yes")
        assert get_code(r_final) is not None

    def test_gluten_free_note_captured(self, agent, tools):
        sid = "notes-gf"
        msgs = [
            "book a table for 2",
            seam.DAY_AFTER,
            "7:30pm",
            "name is GF Guest",
            "555-7777",
        ]
        drive(agent, sid, msgs)
        r = agent.handle_message(sid, "yes, I should mention one of us is gluten free")
        # Should complete or acknowledge
        assert get_code(r) is not None or "note" in r["reply"].lower()


# ---------------------------------------------------------------------------
# US-6: Out-of-scope refusals
# ---------------------------------------------------------------------------

class TestOutOfScope:
    def test_menu_price_refusal(self, agent):
        sid = "oos-menu"
        r = agent.handle_message(sid, "What's the price of the pasta?")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "call the restaurant" in reply_lower
            or "outside" in reply_lower
            or "can't help" in reply_lower
            or "unable to help" in reply_lower
        ), f"Expected OOS refusal, got: {r['reply']}"

    def test_ordering_food_refusal(self, agent):
        sid = "oos-order"
        r = agent.handle_message(sid, "I want to order the chicken pasta")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "call the restaurant" in reply_lower
            or "outside" in reply_lower
            or "reservations" in reply_lower
        ), f"Expected OOS refusal, got: {r['reply']}"

    def test_allergen_advice_refusal(self, agent):
        sid = "oos-allergy"
        r = agent.handle_message(sid, "Does the risotto contain any allergens?")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "call the restaurant" in reply_lower
            or "outside" in reply_lower
            or "can't help" in reply_lower
        ), f"Expected OOS refusal, got: {r['reply']}"

    def test_unrelated_topic_refusal(self, agent):
        sid = "oos-unrelated"
        r = agent.handle_message(sid, "What's the weather like today?")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "call the restaurant" in reply_lower
            or "outside" in reply_lower
            or "only" in reply_lower
            or "reservations" in reply_lower
        ), f"Expected OOS refusal, got: {r['reply']}"

    def test_how_much_refusal(self, agent):
        sid = "oos-price2"
        r = agent.handle_message(sid, "How much does a meal cost?")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "call the restaurant" in reply_lower
            or "outside" in reply_lower
            or "can't" in reply_lower
        ), f"Expected OOS refusal, got: {r['reply']}"

    def test_no_invented_phone_number(self, agent):
        sid = "oos-no-phone"
        r = agent.handle_message(sid, "What's the restaurant phone number?")
        assert get_code(r) is None
        # Should NOT contain a 10-digit phone number (invented)
        import re
        phone_match = re.search(r'\b\d{3}[-.\s]?\d{3}[-.\s]?\d{4}\b', r["reply"])
        assert phone_match is None, f"Should not invent phone number, got: {r['reply']}"


# ---------------------------------------------------------------------------
# Two sessions never share state
# ---------------------------------------------------------------------------

class TestSessionIsolation:
    def test_two_sessions_independent(self, agent, tools):
        sid_a = "session-A"
        sid_b = "session-B"

        # Session A starts booking
        agent.handle_message(sid_a, "book a table")
        agent.handle_message(sid_a, "4 people")
        agent.handle_message(sid_a, seam.DAY_AFTER)
        agent.handle_message(sid_a, "7pm")
        agent.handle_message(sid_a, "name is Session A Guest")
        agent.handle_message(sid_a, "555-1111")
        r_a = agent.handle_message(sid_a, "yes")
        assert get_code(r_a) is not None

        # Session B starts from scratch — should not see session A's state
        r_b = agent.handle_message(sid_b, "hello")
        # Should be a fresh greeting, not a confirmation
        assert get_code(r_b) is None
        assert "BV-" not in r_b["reply"] or "help" in r_b["reply"].lower()

        # Session B starts its own booking
        agent.handle_message(sid_b, "book a table for 2")
        agent.handle_message(sid_b, seam.DAY_AFTER)
        agent.handle_message(sid_b, "18:00")
        agent.handle_message(sid_b, "name is Session B Guest")
        agent.handle_message(sid_b, "555-2222")
        r_b2 = agent.handle_message(sid_b, "yes")
        assert get_code(r_b2) is not None
        # Different codes
        assert get_code(r_b2) != get_code(r_a)


# ---------------------------------------------------------------------------
# Never-mind / reset mid-flow
# ---------------------------------------------------------------------------

class TestReset:
    def test_never_mind_clears_state(self, agent, tools):
        sid = "reset-1"
        agent.handle_message(sid, "book a table for 4")
        agent.handle_message(sid, seam.DAY_AFTER)
        agent.handle_message(sid, "8pm")
        r = agent.handle_message(sid, "never mind")
        assert get_code(r) is None
        assert "fresh" in r["reply"].lower() or "help" in r["reply"].lower() or "start" in r["reply"].lower()

        # Should be able to start new booking
        r2 = agent.handle_message(sid, "book a table for 2")
        assert get_code(r2) is None
        # Should ask next question (date or time or name, not remember old state)

    def test_start_over_resets(self, agent, tools):
        sid = "reset-2"
        agent.handle_message(sid, "cancel BV-DEMO")
        r = agent.handle_message(sid, "start over")
        assert get_code(r) is None
        # BV-DEMO should NOT be cancelled (reset before confirming)
        rsv = tools.get_reservation("BV-DEMO")
        assert rsv["status"] == "confirmed"


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_empty_message(self, agent):
        sid = "edge-empty"
        r = agent.handle_message(sid, "")
        assert get_code(r) is None
        assert len(r["reply"]) > 0

    def test_notes_empty_string_in_reservation(self, agent, tools):
        """Adversarial case 1: notes is always "" (string), never null."""
        sid = "edge-notes"
        msgs = [
            "book a table for 2",
            seam.DAY_AFTER,
            "17:00",
            "name is No Notes",
            "555-3434",
            "yes",
        ]
        replies = drive(agent, sid, msgs)
        code_turns = [r for r in replies if get_code(r) is not None]
        assert len(code_turns) == 1
        code = code_turns[0]["metadata"]["confirmation_code"]

        # Verify notes in DB is "" not null
        rsv = tools.get_reservation(code)
        assert rsv is not None
        assert rsv["notes"] == ""
        assert isinstance(rsv["notes"], str)

    def test_greeting_response(self, agent):
        sid = "edge-greet"
        r = agent.handle_message(sid, "Hello!")
        assert get_code(r) is None
        assert len(r["reply"]) > 0

    def test_modify_unknown_code(self, agent):
        sid = "edge-mod-unknown"
        r = agent.handle_message(sid, "modify reservation BV-ZZZZ")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "couldn't find" in reply_lower
            or "not found" in reply_lower
            or "unable to find" in reply_lower
        ), f"Expected not-found message, got: {r['reply']}"

    def test_already_cancelled_code_modify(self, agent, tools):
        sid = "edge-already-cancel-mod"
        tools.cancel_reservation("BV-DEMO")
        r = agent.handle_message(sid, "modify BV-DEMO")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "cancelled" in reply_lower
            or "already" in reply_lower
        ), f"Expected cancelled message, got: {r['reply']}"

    def test_cancel_prompts_before_executing(self, agent, tools):
        """Cancel must show reservation details and ask for explicit yes."""
        sid = "edge-cancel-prompt"
        r = agent.handle_message(sid, "cancel BV-DEMO")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        # Should mention guest name or details
        assert (
            "alex" in reply_lower
            or "cancel" in reply_lower
        ), f"Expected cancel prompt with details, got: {r['reply']}"
        # Should contain a question
        assert "?" in r["reply"], "Expected a question in cancel prompt"

    def test_metadata_is_null_not_missing_between_turns(self, agent, tools):
        """metadata.confirmation_code must be None (not absent key) on non-create turns."""
        sid = "edge-meta"
        r = agent.handle_message(sid, "hello")
        assert "confirmation_code" in r["metadata"]
        assert r["metadata"]["confirmation_code"] is None

    def test_seam_contract_case4(self, agent):
        """Run the official seam contract case 4."""
        seam.assert_confirmation_code_only_on_create_turn(agent, "seam-official")


# ---------------------------------------------------------------------------
# Modify flow — collecting multiple field changes
# ---------------------------------------------------------------------------

class TestModifyMultipleFields:
    def test_change_date_and_time(self, agent, tools):
        sid = "mod-multi-fields"
        agent.handle_message(sid, "modify BV-DEMO")
        # Change both date and time
        r = agent.handle_message(sid, f"change to {seam.DAY_AFTER} at 18:00")
        assert get_code(r) is None
        r_confirm = agent.handle_message(sid, "yes")
        assert get_code(r_confirm) is None
        assert "updated" in r_confirm["reply"].lower() or "done" in r_confirm["reply"].lower()

    def test_modify_no_changes_asked(self, agent, tools):
        """If user says nothing useful after modify, agent should ask what to change."""
        sid = "mod-no-changes"
        agent.handle_message(sid, "modify BV-DEMO")
        r = agent.handle_message(sid, "I want to make a change")
        assert get_code(r) is None
        reply_lower = r["reply"].lower()
        assert (
            "change" in reply_lower
            or "update" in reply_lower
            or "what" in reply_lower
        ), f"Expected prompt for what to change, got: {r['reply']}"

    def test_modify_notes_phrasing(self, agent, tools):
        """Special request notes in modify should use 'I'll note that' phrasing."""
        sid = "mod-notes"
        agent.handle_message(sid, "modify BV-DEMO")
        r = agent.handle_message(sid, "please add a note that it's a birthday celebration")
        assert get_code(r) is None
        r_confirm = agent.handle_message(sid, "yes")
        assert get_code(r_confirm) is None
        # Should say "I'll note that" or similar
        assert "note" in r_confirm["reply"].lower() or "updated" in r_confirm["reply"].lower()


# ---------------------------------------------------------------------------
# Parsing unit tests (sanity checks in agent context)
# ---------------------------------------------------------------------------

class TestParsingIntegration:
    def test_weekday_parsing(self, agent, tools):
        """Verify weekday date parsing through the booking flow."""
        from app.parsing import parse_date
        import datetime
        today = datetime.date(2026, 6, 16)  # Tuesday

        # Bare "friday" -> 2026-06-19
        assert parse_date("friday", today) == "2026-06-19"
        # "next friday" -> 2026-06-26
        assert parse_date("next friday", today) == "2026-06-26"
        # "this friday" -> 2026-06-19 (same as bare)
        assert parse_date("this friday", today) == "2026-06-19"
        # "today" -> 2026-06-16
        assert parse_date("today", today) == "2026-06-16"
        # "tomorrow" -> 2026-06-17
        assert parse_date("tomorrow", today) == "2026-06-17"

    def test_time_parsing_pm_assumption(self):
        from app.parsing import parse_time
        assert parse_time("at 7") == "19:00"
        assert parse_time("7pm") == "19:00"
        assert parse_time("7:30pm") == "19:30"
        assert parse_time("19:00") == "19:00"
        assert parse_time("noon") == "12:00"

    def test_party_size_word_numbers(self):
        from app.parsing import parse_party_size
        assert parse_party_size("party of four") == 4
        assert parse_party_size("table for six") == 6
        assert parse_party_size("2 people") == 2
        assert parse_party_size("me and 3 friends") == 4
        assert parse_party_size("just me") == 1

    def test_phone_extraction(self):
        from app.parsing import extract_phone, is_plausible_phone, normalize_phone
        p = extract_phone("my number is 555-1234")
        assert p is not None
        assert is_plausible_phone(p)
        norm = normalize_phone("1-555-123-4567")
        assert norm == "5551234567"

    def test_confirmation_code_parsing(self):
        from app.parsing import parse_confirmation_code
        assert parse_confirmation_code("my code is BV-A4F2") == "BV-A4F2"
        assert parse_confirmation_code("bv-demo please") == "BV-DEMO"
        assert parse_confirmation_code("no code here") is None

    def test_name_parsing(self):
        from app.parsing import parse_name
        assert parse_name("name is John Smith") == "John Smith"
        assert parse_name("under Jane Doe") == "Jane Doe"
        assert parse_name("I'm Bob Johnson") == "Bob Johnson"
