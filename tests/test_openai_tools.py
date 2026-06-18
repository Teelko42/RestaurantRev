"""Tests for the strict tool definitions and the tool dispatcher."""
from __future__ import annotations

import json

import pytest

from app.agent_openai.tool_definitions import ALLOWED_TOOLS, tool_definitions
from app.agent_openai.tool_dispatcher import ToolDispatcher, TurnContext
from app.agent_openai.session import OpenAISession, now_seconds
from tests.fixtures import seam_contract as seam


# ---------------------------------------------------------------------------
# Tool definitions — strict schema rules
# ---------------------------------------------------------------------------

class TestToolDefinitions:
    def test_expected_tools_present(self):
        names = {t["name"] for t in tool_definitions()}
        assert names == set(ALLOWED_TOOLS)
        assert {"check_availability", "create_reservation", "get_reservation",
                "find_reservations", "modify_reservation", "cancel_reservation"} <= names

    def test_every_tool_is_strict_with_closed_objects(self):
        for t in tool_definitions():
            assert t["type"] == "function"
            assert t["strict"] is True
            params = t["parameters"]
            assert params["type"] == "object"
            assert params["additionalProperties"] is False
            # Strict mode requires every property to be listed as required.
            assert set(params["required"]) == set(params["properties"].keys()), t["name"]

    def test_optional_fields_are_nullable(self):
        modify = next(t for t in tool_definitions() if t["name"] == "modify_reservation")
        date = modify["parameters"]["properties"]["date"]["type"]
        assert "null" in date  # optional change -> nullable, still required key

    def test_no_dangerous_tools_exposed(self):
        names = {t["name"] for t in tool_definitions()}
        for bad in ("execute_sql", "run_shell", "read_file", "web_search", "eval"):
            assert bad not in names


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

@pytest.fixture()
def setup(tmp_path):
    settings, clock, tools = seam.build_stack(str(tmp_path / "disp.db"))
    return ToolDispatcher(tools), OpenAISession(), tools


def _turn(raw="hello"):
    return TurnContext(turn_id="t1", raw_user=raw, now=now_seconds())


class TestDispatcherValidation:
    def test_unknown_tool_rejected(self, setup):
        disp, sess, _ = setup
        env = disp.dispatch("drop_database", "{}", sess, _turn())
        assert env["ok"] is False
        assert env["error"]["code"] == "unknown_tool"

    def test_malformed_json_rejected(self, setup):
        disp, sess, _ = setup
        env = disp.dispatch("check_availability", "{not json", sess, _turn())
        assert env["ok"] is False
        assert env["error"]["code"] == "invalid_arguments"

    def test_extra_field_rejected(self, setup):
        disp, sess, _ = setup
        args = json.dumps({"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2, "evil": 1})
        env = disp.dispatch("check_availability", args, sess, _turn())
        assert env["ok"] is False
        assert env["error"]["code"] == "invalid_arguments"

    def test_missing_required_field_rejected(self, setup):
        disp, sess, _ = setup
        args = json.dumps({"date": seam.DAY_AFTER, "time": "18:00"})  # no party_size
        env = disp.dispatch("check_availability", args, sess, _turn())
        assert env["ok"] is False
        assert env["error"]["code"] == "invalid_arguments"

    def test_bad_date_format_rejected(self, setup):
        disp, sess, _ = setup
        args = json.dumps({"date": "June 5th", "time": "18:00", "party_size": 2})
        env = disp.dispatch("check_availability", args, sess, _turn())
        assert env["ok"] is False
        assert env["error"]["code"] == "invalid_arguments"


class TestDispatcherResults:
    def test_check_availability_envelope(self, setup):
        disp, sess, _ = setup
        args = json.dumps({"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2})
        env = disp.dispatch("check_availability", args, sess, _turn())
        assert env["ok"] is True
        assert env["data"]["available"] is True
        assert "alternatives" in env["data"]

    def test_get_reservation_returns_full_phone(self, setup):
        disp, sess, _ = setup
        env = disp.dispatch("get_reservation", json.dumps({"confirmation_code": "BV-DEMO"}), sess, _turn())
        assert env["ok"] is True
        data = env["data"]
        # Phone masking is disabled: the full phone is exposed to the model view.
        assert data["phone"] == "555-0123"
        assert "555-0123" in json.dumps(env)

    def test_unknown_reservation_not_found(self, setup):
        disp, sess, _ = setup
        env = disp.dispatch("get_reservation", json.dumps({"confirmation_code": "BV-NOPE"}), sess, _turn())
        assert env["ok"] is False
        assert env["error"]["code"] == "not_found"

    def test_service_validation_becomes_safe_error(self, setup):
        """A Monday (closed) booking surfaces a structured error, not an exception."""
        disp, sess, _ = setup
        # 2026-06-22 is a Monday (closed).
        args = json.dumps({"date": "2026-06-22", "time": "18:00", "party_size": 2,
                           "guest_name": "Mon Day", "phone": "555-1000", "notes": None})
        env = disp.dispatch("create_reservation", args, sess, _turn())
        assert env["ok"] is False
        assert env["error"]["code"] in ("validation_error", "unavailable")
        # No traceback / SQL / db path leaks
        assert "Traceback" not in json.dumps(env)


class TestIdempotency:
    def test_duplicate_create_in_turn_books_once(self, setup):
        disp, sess, tools = setup
        args = json.dumps({"date": seam.DAY_AFTER, "time": "18:30", "party_size": 2,
                           "guest_name": "Dup Once", "phone": "555-2002", "notes": None})
        turn = _turn("yes")
        env1 = disp.dispatch("create_reservation", args, sess, turn)
        env2 = disp.dispatch("create_reservation", args, sess, turn)
        assert env1["ok"] and env2["ok"]
        assert env1["data"]["confirmation_code"] == env2["data"]["confirmation_code"]
        # Only one reservation exists for that phone+date.
        found = tools.lookup_by_name_and_date("Dup Once", seam.DAY_AFTER)
        assert len(found) == 1


class TestCancelGate:
    def _stage(self, disp, sess, code="BV-DEMO"):
        return disp.dispatch("cancel_reservation", json.dumps({"confirmation_code": code}),
                             sess, TurnContext(turn_id="stage", raw_user="cancel BV-DEMO", now=now_seconds()))

    def test_first_call_requires_confirmation(self, setup):
        disp, sess, tools = setup
        env = self._stage(disp, sess)
        assert env["ok"] is False
        assert env["error"]["code"] == "confirmation_required"
        assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"
        assert sess.pending_cancel is not None

    def test_blocked_without_pending(self, setup):
        """A plain affirmative with no prior staged pending must NOT cancel."""
        disp, sess, tools = setup
        env = disp.dispatch("cancel_reservation", json.dumps({"confirmation_code": "BV-DEMO"}),
                            sess, TurnContext(turn_id="t-yes", raw_user="yes", now=now_seconds()))
        assert env["ok"] is False
        assert env["error"]["code"] == "confirmation_required"
        assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"

    def test_blocked_on_vague_response(self, setup):
        disp, sess, tools = setup
        self._stage(disp, sess)  # stage on turn "stage"
        env = disp.dispatch("cancel_reservation", json.dumps({"confirmation_code": "BV-DEMO"}),
                            sess, TurnContext(turn_id="t2", raw_user="hmm what about parking?", now=now_seconds()))
        assert env["ok"] is False
        assert env["error"]["code"] == "confirmation_required"
        assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"

    def test_same_turn_double_call_cannot_bypass(self, setup):
        """Even if the raw turn is affirmative, staging+executing in one turn is blocked."""
        disp, sess, tools = setup
        turn = TurnContext(turn_id="same", raw_user="yes cancel it", now=now_seconds())
        e1 = disp.dispatch("cancel_reservation", json.dumps({"confirmation_code": "BV-DEMO"}), sess, turn)
        e2 = disp.dispatch("cancel_reservation", json.dumps({"confirmation_code": "BV-DEMO"}), sess, turn)
        assert e1["error"]["code"] == "confirmation_required"
        assert e2["error"]["code"] == "confirmation_required"
        assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"

    def test_explicit_confirm_next_turn_executes_once(self, setup):
        disp, sess, tools = setup
        self._stage(disp, sess)
        env = disp.dispatch("cancel_reservation", json.dumps({"confirmation_code": "BV-DEMO"}),
                            sess, TurnContext(turn_id="confirm", raw_user="yes, cancel it", now=now_seconds()))
        assert env["ok"] is True
        assert env["data"]["status"] == "cancelled"
        assert tools.get_reservation("BV-DEMO")["status"] == "cancelled"
        # Slot released — a new party can take it.
        demo = {"date": seam.TOMORROW, "time": "19:00"}
        assert tools.check_availability(demo["date"], demo["time"], 4)["available"] is True
