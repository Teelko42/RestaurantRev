"""HTTP-layer tests for the OpenAI agent: /chat contract, /health, 503 behavior,
and end-to-end browser flows driven through a fake OpenAI client (no network).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent_openai import build_openai_agent
from app.config import Settings
from app.main import create_app
from tests.fixtures import seam_contract as seam
from tests.fixtures.fake_openai import ScriptedOpenAIClient, final, fn_call


def make_app(tmp_path, responses=None, on_call=None):
    settings, clock, tools = seam.build_stack(str(tmp_path / "api.db"))
    client = ScriptedOpenAIClient(responses=responses, on_call=on_call)
    agent = build_openai_agent(tools, settings, client=client)
    app = create_app(settings=settings, agent=agent)
    return app, tools, client, settings


# ---------------------------------------------------------------------------
# /chat contract
# ---------------------------------------------------------------------------

class TestChatContract:
    def test_response_shape(self, tmp_path):
        app, *_ = make_app(tmp_path, on_call=lambda kw: [final("Hi!", intent="help")])
        with TestClient(app) as c:
            r = c.post("/chat", json={"message": "hi"})
        assert r.status_code == 200
        body = r.json()
        assert set(["reply", "session_id", "metadata"]) <= set(body)
        assert "confirmation_code" in body["metadata"]
        assert "state" in body["metadata"]
        st = body["metadata"]["state"]
        assert set(["workflow", "intent", "details", "card"]) <= set(st)

    def test_transcript_persists_same_session(self, tmp_path):
        app, tools, client, _ = make_app(tmp_path, [
            [final("A party of 2 — what date?", intent="book", phase="collecting", draft={"party_size": 2})],
            [final("Got the date. What time?", intent="book", phase="collecting",
                   draft={"party_size": 2, "date": seam.DAY_AFTER})],
        ])
        with TestClient(app) as c:
            r1 = c.post("/chat", json={"message": "table for 2"})
            r2 = c.post("/chat", json={"message": "day after tomorrow"})
        assert r1.json()["session_id"] == r2.json()["session_id"]
        assert r2.json()["metadata"]["state"]["details"]["party_size"] == 2

    def test_ui_state_is_server_authoritative_on_booking(self, tmp_path):
        app, tools, client, _ = make_app(tmp_path, [
            [fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2,
                    "guest_name": "Web Guest", "phone": "555-1234", "notes": None})],
            [final("Booked!", intent="book", phase="confirmed")],
        ])
        with TestClient(app) as c:
            r = c.post("/chat", json={"message": "book it"})
        body = r.json()
        code = body["metadata"]["confirmation_code"]
        assert code and code.startswith("BV-")
        card = body["metadata"]["state"]["card"]
        assert card["type"] == "confirmation"
        assert card["reservation"]["confirmation_code"] == code

    def test_phone_returned_in_full(self, tmp_path):
        app, tools, client, _ = make_app(tmp_path, [
            [fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "18:30", "party_size": 2,
                    "guest_name": "Full Phone", "phone": "555-1234", "notes": None})],
            [final("Booked!", intent="book", phase="confirmed")],
        ])
        with TestClient(app) as c:
            r = c.post("/chat", json={"message": "book it"})
        # Phone masking is disabled: the full phone is returned in the card.
        details = r.json()["metadata"]["state"]["card"]["reservation"]
        assert details["phone"] == "555-1234"


# ---------------------------------------------------------------------------
# Health + not-configured behavior
# ---------------------------------------------------------------------------

class TestHealthAndConfig:
    def test_health_ready_when_configured(self, tmp_path):
        app, *_ = make_app(tmp_path, on_call=lambda kw: [final("Hi")])
        with TestClient(app) as c:
            r = c.get("/health")
        body = r.json()
        assert body["status"] == "ok"
        assert body["agent_ready"] is True
        assert body["agent_provider"] == "openai"
        assert body["model"]
        assert "api_key" not in str(body).lower() or "set" in str(body).lower()

    def test_health_degraded_without_key(self, tmp_path):
        s = Settings(db_path=str(tmp_path / "nokey.db"), timezone="America/Chicago", openai_api_key=None)
        app = create_app(settings=s, agent=None, openai_client=None)
        with TestClient(app) as c:
            r = c.get("/health")
        body = r.json()
        assert r.status_code == 200
        assert body["status"] == "degraded"
        assert body["agent_ready"] is False
        assert body["database"] == "ok"
        assert body["reason"] == "missing_api_key"

    def test_chat_503_without_key(self, tmp_path):
        s = Settings(db_path=str(tmp_path / "nokey2.db"), timezone="America/Chicago", openai_api_key=None)
        app = create_app(settings=s, agent=None, openai_client=None)
        with TestClient(app) as c:
            r = c.post("/chat", json={"message": "book a table"})
        assert r.status_code == 503
        body = r.json()
        assert "error" in body
        assert "OPENAI_API_KEY" in body["error"]
        assert "Traceback" not in r.text

    def test_no_secret_in_health(self, tmp_path):
        s = Settings(db_path=str(tmp_path / "k.db"), timezone="America/Chicago",
                     openai_api_key="sk-do-not-leak-123")
        app = create_app(settings=s, agent=None, openai_client=ScriptedOpenAIClient())
        with TestClient(app) as c:
            r = c.get("/health")
        assert "sk-do-not-leak-123" not in r.text


# ---------------------------------------------------------------------------
# Browser flows with the fake client (booking / alternatives / cancel / refusal)
# ---------------------------------------------------------------------------

class TestBrowserFlows:
    def test_booking_happy_path(self, tmp_path):
        app, tools, client, _ = make_app(tmp_path, [
            [fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2})],
            [final("That's open. Name and phone?", intent="book", phase="collecting",
                   draft={"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2})],
            [fn_call("create_reservation", {"date": seam.DAY_AFTER, "time": "18:00", "party_size": 2,
                    "guest_name": "Happy Path", "phone": "555-8008", "notes": None})],
            [final("Confirmed!", intent="book", phase="confirmed")],
        ])
        with TestClient(app) as c:
            c.post("/chat", json={"message": "table for 2 day after tomorrow at 6"})
            r = c.post("/chat", json={"message": "Happy Path, 555-8008"})
        assert r.json()["metadata"]["confirmation_code"].startswith("BV-")

    def test_alternatives_flow(self, tmp_path):
        app, tools, client, _ = make_app(tmp_path)
        seam.saturate_slot(tools, seam.DAY_AFTER, "19:00")
        client._responses = [
            [fn_call("check_availability", {"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
            [final("That's full — nearby options below.", intent="book", phase="checking",
                   draft={"date": seam.DAY_AFTER, "time": "19:00", "party_size": 4})],
        ]
        with TestClient(app) as c:
            r = c.post("/chat", json={"message": "4 at 7pm day after tomorrow"})
        card = r.json()["metadata"]["state"]["card"]
        assert card["type"] == "alternatives"
        assert card["alternatives"]

    def test_cancel_flow_with_confirmation(self, tmp_path):
        app, tools, client, _ = make_app(tmp_path, [
            [fn_call("cancel_reservation", {"confirmation_code": "BV-DEMO"})],
            [final("That's Alex Rivera's table. Cancel it?", intent="cancel", phase="cancelling")],
            [fn_call("cancel_reservation", {"confirmation_code": "BV-DEMO"})],
            [final("Cancelled.", intent="cancel", phase="cancelled")],
        ])
        with TestClient(app) as c:
            r1 = c.post("/chat", json={"message": "cancel BV-DEMO"})
            assert r1.json()["metadata"]["state"]["card"]["type"] == "cancellation_pending"
            assert tools.get_reservation("BV-DEMO")["status"] == "confirmed"
            r2 = c.post("/chat", json={"message": "yes"})
        assert tools.get_reservation("BV-DEMO")["status"] == "cancelled"
        assert r2.json()["metadata"]["state"]["card"]["type"] == "cancellation_done"

    def test_refusal_flow(self, tmp_path):
        app, tools, client, _ = make_app(tmp_path, [
            [final("I can only help with reservations — please call us about the menu.",
                   intent="out_of_scope", phase="idle")],
        ])
        with TestClient(app) as c:
            r = c.post("/chat", json={"message": "what's the price of the wine?"})
        assert r.status_code == 200
        assert r.json()["metadata"]["confirmation_code"] is None
        # No tool was invoked.
        assert len(client.calls) == 1
