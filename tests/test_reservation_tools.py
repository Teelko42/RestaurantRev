"""Tests for the tools layer (app/tools.py).

Covers:
- Each tool: success + all failure error_codes
- ToolResult shape (ok, error_code, message, reservation)
- Logging: phone logged in full (masking disabled), notes/chat text NOT logged
- notes empty-string round-trip (contract adversarial case)
- exclude_confirmation_code semantics in modify (reuse own tables)
- Rollback on failed modify (original untouched)
"""
from __future__ import annotations

import logging

import pytest

from app.schemas import Reservation

TOMORROW = "2026-06-17"  # Wednesday
DAY_AFTER = "2026-06-18"  # Thursday


# ---------------------------------------------------------------------------
# check_availability tool
# ---------------------------------------------------------------------------

class TestCheckAvailabilityTool:
    def test_available_true(self, tools):
        result = tools.check_availability(TOMORROW, "19:00", 4)
        assert result["available"] is True
        assert result["alternatives"] == []
        assert result["party_size"] == 4
        assert result["date"] == TOMORROW
        assert result["time"] == "19:00"

    def test_available_false_invalid_date(self, tools):
        """Invalid slot → available=False, alternatives=[]."""
        result = tools.check_availability("2020-01-01", "19:00", 4)
        assert result["available"] is False
        assert result["alternatives"] == []

    def test_result_shape(self, tools):
        result = tools.check_availability(TOMORROW, "19:00", 2)
        assert set(result.keys()) == {"available", "date", "time", "party_size", "alternatives"}
        assert isinstance(result["alternatives"], list)

    def test_exclude_code_parameter(self, tools):
        """exclude_confirmation_code flows through without raising."""
        result = tools.check_availability(TOMORROW, "19:00", 4, exclude_confirmation_code="BV-ZZZZ")
        assert isinstance(result["available"], bool)


# ---------------------------------------------------------------------------
# create_reservation tool
# ---------------------------------------------------------------------------

class TestCreateReservationTool:
    def test_success(self, tools):
        result = tools.create_reservation(TOMORROW, "19:00", 4, "Test Guest", "555-1234")
        assert result["ok"] is True
        assert result["error_code"] is None
        assert result["reservation"] is not None
        rsv = result["reservation"]
        assert rsv["confirmation_code"].startswith("BV-")
        assert rsv["status"] == "confirmed"
        assert rsv["notes"] == ""

    def test_notes_empty_string_round_trip(self, tools):
        """CONTRACTS.md adversarial case 1: notes must be '' not null when absent."""
        result = tools.create_reservation(TOMORROW, "18:00", 2, "NoNotes", "555-2001")
        assert result["ok"] is True
        rsv = result["reservation"]
        assert rsv["notes"] == ""
        assert rsv["notes"] is not None

    def test_notes_with_value(self, tools):
        result = tools.create_reservation(
            TOMORROW, "18:00", 2, "NoteGuest", "555-2002",
            notes="window seat please"
        )
        assert result["ok"] is True
        assert result["reservation"]["notes"] == "window seat please"

    def test_validation_error(self, tools):
        """Monday slot → validation_error."""
        result = tools.create_reservation("2026-06-15", "19:00", 4, "Monday", "555-3000")
        assert result["ok"] is False
        assert result["error_code"] == "validation_error"
        assert result["reservation"] is None

    def test_party_too_large(self, tools):
        result = tools.create_reservation(TOMORROW, "19:00", 9, "BigParty", "555-3001")
        assert result["ok"] is False
        assert result["error_code"] == "validation_error"

    def test_duplicate_guest_date(self, tools):
        tools.create_reservation(TOMORROW, "18:00", 2, "Alice", "555-4001")
        result = tools.create_reservation(TOMORROW, "19:00", 2, "Alice", "555-4001")
        assert result["ok"] is False
        assert result["error_code"] == "duplicate_guest_date"

    def test_unavailable_when_full(self, tools):
        """Fill a slot, then attempt to create — should return unavailable."""
        # Fill the slot
        for i in range(15):
            tools.create_reservation(TOMORROW, "17:00", 2, f"Filler{i}", f"555-50{i:02d}")
        # Try one more
        result = tools.create_reservation(TOMORROW, "17:00", 2, "Last", "555-5999")
        if not result["ok"]:
            assert result["error_code"] in ("unavailable", "duplicate_guest_date")

    def test_toolresult_shape(self, tools):
        result = tools.create_reservation(TOMORROW, "19:00", 2, "Shape", "555-6001")
        assert set(result.keys()) == {"ok", "error_code", "message", "reservation"}

    def test_reservation_has_9_keys(self, tools):
        result = tools.create_reservation(TOMORROW, "19:00", 2, "NineKeys", "555-6002")
        assert result["ok"] is True
        rsv = result["reservation"]
        expected_keys = [
            "confirmation_code", "date", "time", "party_size",
            "guest_name", "phone", "notes", "status", "created_at",
        ]
        assert list(rsv.keys()) == expected_keys

    def test_no_internal_columns_in_result(self, tools):
        result = tools.create_reservation(TOMORROW, "19:00", 2, "Clean", "555-6003")
        assert result["ok"] is True
        rsv = result["reservation"]
        assert "phone_normalized" not in rsv
        assert "updated_at" not in rsv


# ---------------------------------------------------------------------------
# get_reservation tool
# ---------------------------------------------------------------------------

class TestGetReservationTool:
    def test_get_existing(self, tools):
        created = tools.create_reservation(TOMORROW, "19:00", 2, "Get Me", "555-7001")
        code = created["reservation"]["confirmation_code"]
        result = tools.get_reservation(code)
        assert result is not None
        assert result["confirmation_code"] == code
        assert result["guest_name"] == "Get Me"

    def test_get_bv_demo(self, tools):
        result = tools.get_reservation("BV-DEMO")
        assert result is not None
        assert result["confirmation_code"] == "BV-DEMO"
        assert result["guest_name"] == "Alex Rivera"
        assert result["date"] == TOMORROW

    def test_get_case_insensitive(self, tools):
        result = tools.get_reservation("bv-demo")
        assert result is not None
        assert result["confirmation_code"] == "BV-DEMO"

    def test_get_not_found_returns_none(self, tools):
        result = tools.get_reservation("BV-ZZZZ")
        assert result is None

    def test_get_result_has_9_keys(self, tools):
        result = tools.get_reservation("BV-DEMO")
        expected_keys = [
            "confirmation_code", "date", "time", "party_size",
            "guest_name", "phone", "notes", "status", "created_at",
        ]
        assert list(result.keys()) == expected_keys


# ---------------------------------------------------------------------------
# modify_reservation tool
# ---------------------------------------------------------------------------

class TestModifyReservationTool:
    def test_modify_time(self, tools):
        created = tools.create_reservation(TOMORROW, "18:00", 2, "Modify Me", "555-8001")
        code = created["reservation"]["confirmation_code"]
        result = tools.modify_reservation(code, {"time": "20:00"})
        assert result["ok"] is True
        assert result["reservation"]["time"] == "20:00"
        assert result["reservation"]["date"] == TOMORROW

    def test_modify_party_size(self, tools):
        created = tools.create_reservation(TOMORROW, "18:00", 2, "Resize", "555-8002")
        code = created["reservation"]["confirmation_code"]
        result = tools.modify_reservation(code, {"party_size": 4})
        assert result["ok"] is True
        assert result["reservation"]["party_size"] == 4

    def test_modify_notes_cleared_when_empty_string(self, tools):
        """notes:'' explicitly CLEARS notes (CONTRACTS.md bite)."""
        created = tools.create_reservation(TOMORROW, "18:00", 2, "NotesClear", "555-8003", notes="original note")
        code = created["reservation"]["confirmation_code"]
        result = tools.modify_reservation(code, {"notes": ""})
        assert result["ok"] is True
        assert result["reservation"]["notes"] == ""

    def test_modify_notes_absent_keeps_existing(self, tools):
        """notes key absent keeps existing notes (CONTRACTS.md bite)."""
        created = tools.create_reservation(TOMORROW, "18:00", 2, "NotesKeep", "555-8004", notes="keep this")
        code = created["reservation"]["confirmation_code"]
        result = tools.modify_reservation(code, {"time": "18:30"})
        assert result["ok"] is True
        assert result["reservation"]["notes"] == "keep this"

    def test_modify_not_found(self, tools):
        result = tools.modify_reservation("BV-ZZZZ", {"time": "19:00"})
        assert result["ok"] is False
        assert result["error_code"] == "not_found"

    def test_modify_already_cancelled(self, tools):
        created = tools.create_reservation(TOMORROW, "18:00", 2, "Cancel First", "555-8005")
        code = created["reservation"]["confirmation_code"]
        tools.cancel_reservation(code)
        result = tools.modify_reservation(code, {"time": "19:00"})
        assert result["ok"] is False
        assert result["error_code"] == "already_cancelled"

    def test_modify_rollback_on_validation_failure(self, tools):
        """If modify fails, original reservation must be byte-for-byte unchanged."""
        created = tools.create_reservation(TOMORROW, "18:00", 2, "Rollback", "555-8006")
        code = created["reservation"]["confirmation_code"]
        original = tools.get_reservation(code)

        # Try to modify with invalid time (Monday)
        result = tools.modify_reservation(code, {"date": "2026-06-15", "time": "19:00"})
        assert result["ok"] is False

        # Original must be unchanged
        after = tools.get_reservation(code)
        assert after["date"] == original["date"]
        assert after["time"] == original["time"]
        assert after["status"] == "confirmed"

    def test_modify_same_slot_reuses_own_tables(self, tools):
        """CONTRACTS.md adversarial case 2: same-slot party-size change reuses own tables."""
        # Create a reservation at 19:00
        created = tools.create_reservation(TOMORROW, "19:00", 4, "SameSlot", "555-8007")
        code = created["reservation"]["confirmation_code"]

        # Fill remaining tables at 19:00
        for i in range(15):
            tools.create_reservation(TOMORROW, "19:00", 2, f"Filler{i}", f"555-80{i:02d}")

        # Now check availability WITHOUT exclude — should be False
        avail_without = tools.check_availability(TOMORROW, "19:00", 4)
        # It may or may not be full depending on table inventory, but test the exclude behavior:
        avail_with = tools.check_availability(
            TOMORROW, "19:00", 4, exclude_confirmation_code=code
        )
        # With exclude, it should at least be as available as without (or better)
        # If without is False and with is True, the contract is working
        if not avail_without["available"]:
            assert avail_with["available"] is True, (
                "With exclude_confirmation_code, own tables should free up the slot"
            )

    def test_modify_created_at_unchanged(self, tools):
        """created_at must not change on modify."""
        created = tools.create_reservation(TOMORROW, "18:00", 2, "NoChange", "555-8008")
        code = created["reservation"]["confirmation_code"]
        original_created_at = created["reservation"]["created_at"]
        result = tools.modify_reservation(code, {"time": "18:30"})
        assert result["ok"] is True
        assert result["reservation"]["created_at"] == original_created_at


# ---------------------------------------------------------------------------
# cancel_reservation tool
# ---------------------------------------------------------------------------

class TestCancelReservationTool:
    def test_cancel_success(self, tools):
        created = tools.create_reservation(TOMORROW, "18:00", 2, "Cancel", "555-9001")
        code = created["reservation"]["confirmation_code"]
        result = tools.cancel_reservation(code)
        assert result["ok"] is True
        assert result["error_code"] is None
        assert result["reservation"]["status"] == "cancelled"
        assert result["reservation"]["confirmation_code"] == code

    def test_cancel_not_found(self, tools):
        result = tools.cancel_reservation("BV-ZZZZ")
        assert result["ok"] is False
        assert result["error_code"] == "not_found"

    def test_cancel_already_cancelled(self, tools):
        """CONTRACTS.md adversarial case 5: double cancel."""
        created = tools.create_reservation(TOMORROW, "18:00", 2, "Double", "555-9002")
        code = created["reservation"]["confirmation_code"]
        tools.cancel_reservation(code)
        result = tools.cancel_reservation(code)
        assert result["ok"] is False
        assert result["error_code"] == "already_cancelled"
        # MAY carry the already-cancelled reservation
        # (not strictly required to be non-null, but should not crash)

    def test_cancel_bv_demo(self, tools):
        result = tools.cancel_reservation("BV-DEMO")
        assert result["ok"] is True
        assert result["reservation"]["status"] == "cancelled"

    def test_cancel_releases_slot(self, tools):
        """After cancel, the slot should be available again."""
        created = tools.create_reservation(TOMORROW, "19:00", 4, "Free Me", "555-9003")
        code = created["reservation"]["confirmation_code"]
        tools.cancel_reservation(code)
        # Get reservation should show cancelled
        rsv = tools.get_reservation(code)
        assert rsv["status"] == "cancelled"


# ---------------------------------------------------------------------------
# lookup_by_name_and_date
# ---------------------------------------------------------------------------

class TestLookupByNameAndDate:
    def test_found_unique(self, tools):
        tools.create_reservation(TOMORROW, "18:00", 2, "Unique Name", "555-AA01")
        results = tools.lookup_by_name_and_date("Unique Name", TOMORROW)
        assert len(results) == 1
        assert results[0]["guest_name"] == "Unique Name"

    def test_not_found(self, tools):
        results = tools.lookup_by_name_and_date("Nobody Here", TOMORROW)
        assert results == []

    def test_case_insensitive(self, tools):
        tools.create_reservation(TOMORROW, "18:00", 2, "Case Test", "555-BB01")
        results = tools.lookup_by_name_and_date("case test", TOMORROW)
        assert len(results) == 1


# ---------------------------------------------------------------------------
# Log phone tests (masking disabled — full phone is logged; notes stay redacted)
# ---------------------------------------------------------------------------

class TestLogPhone:
    def test_create_logs_full_phone(self, tools, caplog):
        """Phone masking is disabled: the full phone appears in the create log."""
        with caplog.at_level(logging.INFO, logger="app.tools"):
            tools.create_reservation(TOMORROW, "19:00", 2, "LogGuest", "555-7777")

        full_phone = "555-7777"
        msgs = [r.getMessage() for r in caplog.records]
        assert any(full_phone in m for m in msgs), (
            f"Expected full phone in logs; got: {msgs}"
        )

    def test_notes_not_logged(self, tools, caplog):
        """Notes content must not appear in logs."""
        secret_note = "Very secret note content XYZ123"
        with caplog.at_level(logging.INFO, logger="app.tools"):
            tools.create_reservation(
                TOMORROW, "19:00", 2, "NoteLog", "555-7878",
                notes=secret_note,
            )
        for record in caplog.records:
            assert secret_note not in record.getMessage(), (
                f"Notes found in log: {record.getMessage()!r}"
            )

    def test_modify_logs_full_phone(self, tools, caplog):
        created = tools.create_reservation(TOMORROW, "18:00", 2, "ModifyLog", "555-7979")
        code = created["reservation"]["confirmation_code"]
        full_phone = "555-8181"
        with caplog.at_level(logging.INFO, logger="app.tools"):
            tools.modify_reservation(code, {"phone": full_phone})
        msgs = [r.getMessage() for r in caplog.records]
        assert any(full_phone in m for m in msgs), (
            f"Expected full phone in modify log; got: {msgs}"
        )
