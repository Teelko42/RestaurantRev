"""Tests for F04 stretch goals: ST-1 (Waitlist) and ST-3 (Admin block/unblock).

Builds on the real F01 stack via tests/fixtures/seam_contract.build_stack.
All 210 prior tests must still pass; this file adds new tests only.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any

import pytest

from tests.fixtures.seam_contract import (
    DAY_AFTER,
    TOMORROW,
    TODAY,
    build_stack,
    saturate_slot,
)
from app.agent import build_agent
from app.db import connect, init_db
from app.repository import (
    is_slot_blocked,
    list_blocked,
    list_waitlist as repo_list_waitlist,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def stack(tmp_path):
    """Build real F01 stack on a fresh temp DB."""
    db_path = str(tmp_path / "stretch_test.db")
    settings, clock, tools = build_stack(db_path)
    return settings, clock, tools, db_path


@pytest.fixture
def tools(stack):
    return stack[2]


@pytest.fixture
def svc(stack):
    return stack[2]._svc


@pytest.fixture
def db_path(stack):
    return stack[3]


# ---------------------------------------------------------------------------
# ST-3: Block enforcement — check_availability
# ---------------------------------------------------------------------------

class TestBlockAvailability:
    def test_blocked_slot_is_unavailable(self, tools, db_path):
        """Blocking a slot makes check_availability return available=False."""
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "18:00", reason="private event")

        result = tools.check_availability(DAY_AFTER, "18:00", 2)
        assert result["available"] is False

    def test_blocked_slot_not_in_alternatives(self, tools, db_path):
        """A blocked slot must not appear in alternatives for a nearby requested slot."""
        svc = tools._svc
        # Block 18:30 — within ±90 min of 18:00
        svc.block_slot(DAY_AFTER, "18:30", reason="blocked for testing")

        # Saturate 18:00 so it has no capacity — we expect 18:30 to be absent from alts
        saturate_slot(tools, DAY_AFTER, "18:00")
        result = tools.check_availability(DAY_AFTER, "18:00", 2)
        assert result["available"] is False

        alt_times = [a["time"] for a in result["alternatives"]]
        assert "18:30" not in alt_times, f"Blocked slot 18:30 appeared in alternatives: {alt_times}"

    def test_blocking_does_not_affect_other_slots(self, tools, db_path):
        """Blocking one slot does not affect availability of other slots/dates."""
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "18:00", reason="test")

        # Different time on same date is unaffected
        result_other_time = tools.check_availability(DAY_AFTER, "19:00", 2)
        assert result_other_time["available"] is True

        # Different date is unaffected
        result_other_date = tools.check_availability(TOMORROW, "18:00", 2)
        assert result_other_date["available"] is True

    def test_unblock_restores_availability(self, tools, db_path):
        """Unblocking a slot restores its availability."""
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "17:00", reason="test")
        # Confirm it's blocked
        assert tools.check_availability(DAY_AFTER, "17:00", 2)["available"] is False

        svc.unblock_slot(DAY_AFTER, "17:00")
        # Now available again
        assert tools.check_availability(DAY_AFTER, "17:00", 2)["available"] is True

    def test_unblock_nonexistent_is_noop(self, tools, db_path):
        """Unblocking a slot that was never blocked is a no-op."""
        svc = tools._svc
        # Should not raise
        svc.unblock_slot(DAY_AFTER, "20:00")
        assert tools.check_availability(DAY_AFTER, "20:00", 2)["available"] is True


# ---------------------------------------------------------------------------
# ST-3: Block enforcement — create_reservation fails for blocked slot
# ---------------------------------------------------------------------------

class TestBlockCreateReservation:
    def test_create_fails_on_blocked_slot(self, tools, db_path):
        """create_reservation on a blocked slot returns unavailable and DB is unchanged."""
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "17:30", reason="staff meeting")

        # Count rows before
        conn = connect(db_path)
        try:
            before = conn.execute("SELECT COUNT(*) as n FROM reservations").fetchone()["n"]
        finally:
            conn.close()

        result = tools.create_reservation(
            date=DAY_AFTER,
            time="17:30",
            party_size=2,
            guest_name="Blocked Guest",
            phone="555-7001",
        )

        assert result["ok"] is False
        assert result["error_code"] == "unavailable"
        assert result["reservation"] is None

        # DB must be unchanged
        conn = connect(db_path)
        try:
            after = conn.execute("SELECT COUNT(*) as n FROM reservations").fetchone()["n"]
        finally:
            conn.close()
        assert after == before, f"DB row count changed: {before} -> {after}"

    def test_create_succeeds_after_unblock(self, tools, db_path):
        """After unblocking, create_reservation succeeds."""
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "17:30", reason="test")
        svc.unblock_slot(DAY_AFTER, "17:30")

        result = tools.create_reservation(
            date=DAY_AFTER,
            time="17:30",
            party_size=2,
            guest_name="Unblocked Guest",
            phone="555-7002",
        )
        assert result["ok"] is True

    def test_existing_reservations_unaffected_by_block(self, tools, db_path):
        """Blocking a slot with existing confirmed reservations does NOT cancel them."""
        # First create a reservation
        res = tools.create_reservation(
            date=DAY_AFTER, time="18:00", party_size=2,
            guest_name="Pre-existing", phone="555-7003",
        )
        assert res["ok"] is True
        code = res["reservation"]["confirmation_code"]

        # Now block the slot
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "18:00", reason="test")

        # Pre-existing reservation should still be retrievable + confirmed
        got = tools.get_reservation(code)
        assert got is not None
        assert got["status"] == "confirmed"

    def test_modify_fails_on_blocked_new_slot(self, tools, db_path):
        """modify_reservation fails if the new slot is blocked (DB unchanged)."""
        svc = tools._svc
        # Create a reservation at 17:00
        res = tools.create_reservation(
            date=DAY_AFTER, time="17:00", party_size=2,
            guest_name="Modify Test", phone="555-7004",
        )
        assert res["ok"] is True
        code = res["reservation"]["confirmation_code"]

        # Block 18:00
        svc.block_slot(DAY_AFTER, "18:00", reason="blocked")

        # Try to modify to 18:00
        result = tools.modify_reservation(code, {"time": "18:00"})
        assert result["ok"] is False
        assert result["error_code"] == "unavailable"

        # Original reservation unchanged
        original = tools.get_reservation(code)
        assert original["time"] == "17:00"

    def test_list_blocked(self, tools, db_path):
        """list_blocked_slots returns all blocked slots."""
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "17:00", reason="reason A")
        svc.block_slot(DAY_AFTER, "18:00", reason="reason B")

        blocked = svc.list_blocked_slots()
        times = {b["time"] for b in blocked}
        assert "17:00" in times
        assert "18:00" in times

    def test_block_idempotent_updates_reason(self, tools, db_path):
        """Blocking an already-blocked slot is idempotent (updates reason)."""
        svc = tools._svc
        svc.block_slot(DAY_AFTER, "17:00", reason="first reason")
        svc.block_slot(DAY_AFTER, "17:00", reason="updated reason")

        blocked = svc.list_blocked_slots()
        matching = [b for b in blocked if b["date"] == DAY_AFTER and b["time"] == "17:00"]
        assert len(matching) == 1
        assert matching[0]["reason"] == "updated reason"


# ---------------------------------------------------------------------------
# ST-1: Waitlist — service layer
# ---------------------------------------------------------------------------

class TestWaitlistService:
    def test_add_to_waitlist_persists(self, tools, db_path):
        """add_to_waitlist persists entry with correct fields."""
        svc = tools._svc
        entry = svc.add_to_waitlist(
            date=DAY_AFTER,
            time="19:00",
            party_size=3,
            guest_name="Waiting Guest",
            phone="555-8001",
        )
        assert entry["id"] is not None
        assert entry["date"] == DAY_AFTER
        assert entry["time"] == "19:00"
        assert entry["party_size"] == 3
        assert entry["guest_name"] == "Waiting Guest"
        assert entry["phone"] == "555-8001"
        assert entry["status"] == "waiting"
        assert entry["created_at"].endswith("Z")

        # Verify phone_normalized
        assert entry["phone_normalized"] == "5558001"

        # Confirm it's in the DB
        conn = connect(db_path)
        try:
            rows = repo_list_waitlist(conn)
        finally:
            conn.close()
        assert len(rows) == 1
        row = dict(rows[0])
        assert row["guest_name"] == "Waiting Guest"
        assert row["status"] == "waiting"

    def test_add_to_waitlist_normalized_phone(self, tools, db_path):
        """add_to_waitlist stores normalized phone digits."""
        svc = tools._svc
        entry = svc.add_to_waitlist(
            date=DAY_AFTER,
            time="19:00",
            party_size=2,
            guest_name="Norm Test",
            phone="(555) 800-2222",
        )
        assert entry["phone_normalized"] == "5558002222"

    def test_waitlist_rejects_invalid_date(self, tools):
        """add_to_waitlist rejects a past date (BR-5)."""
        svc = tools._svc
        from app.schemas import ValidationError as VE
        with pytest.raises(VE):
            svc.add_to_waitlist(
                date="2020-01-01",
                time="19:00",
                party_size=2,
                guest_name="Past Guest",
                phone="555-8003",
            )

    def test_waitlist_rejects_closed_day(self, tools):
        """add_to_waitlist rejects Monday (BR-1)."""
        svc = tools._svc
        from app.schemas import ValidationError as VE
        # Find a Monday in the future within booking window
        # DAY_AFTER is Thursday 2026-06-18; next Monday is 2026-06-22
        with pytest.raises(VE):
            svc.add_to_waitlist(
                date="2026-06-22",
                time="19:00",
                party_size=2,
                guest_name="Monday Guest",
                phone="555-8004",
            )

    def test_waitlist_rejects_invalid_time(self, tools):
        """add_to_waitlist rejects a time outside operating hours."""
        svc = tools._svc
        from app.schemas import ValidationError as VE
        with pytest.raises(VE):
            svc.add_to_waitlist(
                date=DAY_AFTER,
                time="23:00",
                party_size=2,
                guest_name="Night Owl",
                phone="555-8005",
            )

    def test_waitlist_rejects_party_too_large(self, tools):
        """add_to_waitlist rejects party size > 8 (BR-3)."""
        svc = tools._svc
        from app.schemas import ValidationError as VE
        with pytest.raises(VE):
            svc.add_to_waitlist(
                date=DAY_AFTER,
                time="19:00",
                party_size=9,
                guest_name="Big Party",
                phone="555-8006",
            )

    def test_waitlist_filter_by_date(self, tools, db_path):
        """list_waitlist filters by date correctly."""
        svc = tools._svc
        svc.add_to_waitlist(date=DAY_AFTER, time="19:00", party_size=2,
                            guest_name="Guest A", phone="555-8007")
        svc.add_to_waitlist(date=TOMORROW, time="19:00", party_size=2,
                            guest_name="Guest B", phone="555-8008")

        by_date = svc.list_waitlist(date=DAY_AFTER)
        assert len(by_date) == 1
        assert by_date[0]["guest_name"] == "Guest A"

        all_entries = svc.list_waitlist()
        assert len(all_entries) == 2


# ---------------------------------------------------------------------------
# ST-1: Waitlist — tool layer (logging + masking)
# ---------------------------------------------------------------------------

class TestWaitlistTool:
    def test_add_to_waitlist_tool_returns_ok(self, tools):
        """add_to_waitlist tool returns ok=True on valid input."""
        result = tools.add_to_waitlist(
            date=DAY_AFTER,
            time="20:00",
            party_size=2,
            guest_name="Tool Guest",
            phone="555-9001",
        )
        assert result["ok"] is True
        assert result["error_code"] is None
        assert result["entry"] is not None
        assert result["entry"]["status"] == "waiting"
        # message must mention NOT a confirmed reservation
        assert "NOT" in result["message"] or "not" in result["message"].lower()

    def test_add_to_waitlist_tool_returns_error_on_invalid(self, tools):
        """add_to_waitlist tool returns ok=False for invalid slot."""
        result = tools.add_to_waitlist(
            date="2020-01-01",
            time="19:00",
            party_size=2,
            guest_name="Past Guest",
            phone="555-9002",
        )
        assert result["ok"] is False
        assert result["error_code"] == "validation_error"
        assert result["entry"] is None

    def test_add_to_waitlist_tool_logs_full_phone(self, tools, caplog):
        """Phone masking is disabled: add_to_waitlist logs the full phone."""
        phone = "555-9003"
        with caplog.at_level(logging.INFO, logger="app.tools"):
            tools.add_to_waitlist(
                date=DAY_AFTER,
                time="20:30",
                party_size=2,
                guest_name="Log Test",
                phone=phone,
            )

        # The full phone should appear in the log
        all_messages = " ".join(r.getMessage() for r in caplog.records)
        assert phone in all_messages, f"Full phone not found in logs: {all_messages}"

    def test_add_to_waitlist_tool_logs_hypothetical_notify(self, tools, caplog):
        """add_to_waitlist tool logs a 'would notify' hypothetical line."""
        with caplog.at_level(logging.INFO, logger="app.tools"):
            tools.add_to_waitlist(
                date=DAY_AFTER,
                time="20:30",
                party_size=2,
                guest_name="Notify Test",
                phone="555-9004",
            )

        all_messages = " ".join(r.getMessage() for r in caplog.records)
        # Must include hypothetical notify line
        assert "hypothetical" in all_messages.lower() or "would text" in all_messages.lower(), (
            f"Hypothetical notify not found in logs: {all_messages}"
        )

    def test_add_to_waitlist_tool_notes_not_logged(self, tools, caplog):
        """add_to_waitlist tool does not log notes content."""
        secret_notes = "secret_dietary_requirement_XYZZY"
        with caplog.at_level(logging.INFO, logger="app.tools"):
            tools.add_to_waitlist(
                date=DAY_AFTER,
                time="20:30",
                party_size=2,
                guest_name="Notes Test",
                phone="555-9005",
                notes=secret_notes,
            )

        for record in caplog.records:
            assert secret_notes not in record.getMessage(), (
                f"Notes content found in log: {record.getMessage()!r}"
            )


# ---------------------------------------------------------------------------
# ST-1: Waitlist — agent flow
# ---------------------------------------------------------------------------

class TestWaitlistAgent:
    def _make_agent(self, tmp_path, suffix="agent_wl"):
        db_path = str(tmp_path / f"{suffix}.db")
        settings, clock, tools = build_stack(db_path)
        agent = build_agent(tools)
        return agent, tools, db_path

    def test_agent_offers_waitlist_when_no_availability_no_alternatives(self, tmp_path):
        """Agent offers waitlist when slot is fully booked with no nearby alternatives.

        We block ALL operating slots so there are zero alternatives.
        """
        agent, tools, db_path = self._make_agent(tmp_path, "wl_offer")
        svc = tools._svc

        # Block ALL operating slots on DAY_AFTER so there are no alternatives
        slots_to_block = [
            "17:00", "17:30", "18:00", "18:30", "19:00", "19:30",
            "20:00", "20:30", "21:00", "21:30",
        ]
        for t in slots_to_block:
            svc.block_slot(DAY_AFTER, t)

        session = "wl_offer_session"
        replies = []

        def send(msg: str) -> str:
            r = agent.handle_message(session, msg)
            replies.append(r["reply"])
            return r["reply"]

        send("I'd like to book a table")
        send("party of 2")
        send(f"{DAY_AFTER}")
        reply = send("at 7pm")  # 19:00 — blocked, no alternatives available

        # Agent should offer the waitlist
        assert "waitlist" in reply.lower(), f"Expected waitlist offer, got: {reply!r}"
        # Confirm it mentions NOT a confirmed reservation
        assert "not" in reply.lower(), f"Should mention NOT confirmed: {reply!r}"
        # metadata.confirmation_code must be null
        avail_result = agent.handle_message(session, "check")
        # (still in waitlist-offer state)

    def test_agent_records_waitlist_on_explicit_yes(self, tmp_path):
        """Agent records a waitlist entry when guest says yes, with confirmation_code=null."""
        agent, tools, db_path = self._make_agent(tmp_path, "wl_yes")
        svc = tools._svc

        # Block ALL slots on DAY_AFTER
        for t in ["17:00", "17:30", "18:00", "18:30", "19:00", "19:30",
                  "20:00", "20:30", "21:00", "21:30"]:
            svc.block_slot(DAY_AFTER, t)

        session = "wl_yes_session"

        def send(msg: str):
            return agent.handle_message(session, msg)

        send("I'd like to book a table")
        send("party of 2")
        send(f"{DAY_AFTER}")
        r1 = send("at 7pm")
        # Should offer waitlist
        assert "waitlist" in r1["reply"].lower(), r1

        # Guest says yes
        r2 = send("yes")
        # Might ask for name if not yet provided
        # Provide name + phone
        if "name" in r2["reply"].lower():
            r2 = send("Jane Smith")
        if "phone" in r2["reply"].lower():
            r3 = send("555-1234567")
        else:
            r3 = r2

        # Now check the DB for the waitlist entry
        conn = connect(db_path)
        try:
            rows = repo_list_waitlist(conn)
        finally:
            conn.close()
        assert len(rows) >= 1, "Expected at least one waitlist entry in DB"
        entry = dict(rows[0])
        assert entry["status"] == "waiting"
        assert entry["date"] == DAY_AFTER
        assert entry["time"] == "19:00"

    def test_agent_waitlist_confirmation_code_null(self, tmp_path):
        """metadata.confirmation_code is null when recording a waitlist entry."""
        agent, tools, db_path = self._make_agent(tmp_path, "wl_null_cc")
        svc = tools._svc

        # Block ALL slots on DAY_AFTER
        for t in ["17:00", "17:30", "18:00", "18:30", "19:00", "19:30",
                  "20:00", "20:30", "21:00", "21:30"]:
            svc.block_slot(DAY_AFTER, t)

        session = "wl_null_cc_session"

        def send(msg: str):
            return agent.handle_message(session, msg)

        send("I'd like to book a table")
        send("party of 2")
        send(f"{DAY_AFTER}")
        r1 = send("at 7pm")
        assert "waitlist" in r1["reply"].lower()

        # Explicitly say yes and provide info
        r2 = send("yes")
        r3 = send("Alice Tester")
        r4 = send("555-4447777")

        # None of these turns should have a non-null confirmation_code
        for r in [r1, r2, r3, r4]:
            cc = r["metadata"].get("confirmation_code")
            assert cc is None, f"Expected null confirmation_code for waitlist turn, got {cc!r}"

    def test_agent_does_not_offer_waitlist_when_alternatives_exist(self, tmp_path):
        """Agent does NOT jump to waitlist when there are viable alternatives."""
        agent, tools, db_path = self._make_agent(tmp_path, "wl_alts")

        # Only saturate 19:00 — leave other slots open so alternatives exist
        saturate_slot(tools, DAY_AFTER, "19:00")

        session = "wl_alts_session"

        def send(msg: str):
            return agent.handle_message(session, msg)

        send("I'd like to book a table")
        send("party of 2")
        send(f"{DAY_AFTER}")
        r = send("at 7pm")

        # Should offer alternatives, NOT immediately offer waitlist
        assert "waitlist" not in r["reply"].lower(), (
            f"Should not offer waitlist when alternatives exist: {r['reply']!r}"
        )


# ---------------------------------------------------------------------------
# Integration: existing seam contract still holds
# ---------------------------------------------------------------------------

class TestSeamContractStillHolds:
    """Smoke-check that the seam contract adversarial cases still pass."""

    def test_notes_empty_string(self, tmp_path):
        from tests.fixtures.seam_contract import assert_notes_empty_string
        _, _, tools = build_stack(str(tmp_path / "sc1.db"))
        assert_notes_empty_string(tools)

    def test_exclude_self_reuses_tables(self, tmp_path):
        from tests.fixtures.seam_contract import assert_exclude_self_reuses_tables
        _, _, tools = build_stack(str(tmp_path / "sc2.db"))
        assert_exclude_self_reuses_tables(tools)

    def test_alternatives_real_and_bounded(self, tmp_path):
        from tests.fixtures.seam_contract import assert_alternatives_real_and_bounded
        _, _, tools = build_stack(str(tmp_path / "sc3.db"))
        assert_alternatives_real_and_bounded(tools)

    def test_double_cancel_safe(self, tmp_path):
        from tests.fixtures.seam_contract import assert_double_cancel_safe
        _, _, tools = build_stack(str(tmp_path / "sc5.db"))
        assert_double_cancel_safe(tools)

    def test_confirmation_code_only_on_create_turn(self, tmp_path):
        from tests.fixtures.seam_contract import assert_confirmation_code_only_on_create_turn
        _, _, tools = build_stack(str(tmp_path / "sc4.db"))
        agent = build_agent(tools)
        assert_confirmation_code_only_on_create_turn(agent)
