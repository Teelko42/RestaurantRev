"""FastAPI layer tests for Bella Vista Reservation Agent.

Tests the HTTP API using FastAPI TestClient with dependency-injected agents.
Uses the shared seam fixture (build_stack) for tests requiring the real stack.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.fixtures import seam_contract as seam


# ---------------------------------------------------------------------------
# Helper: stub agents for isolation tests
# ---------------------------------------------------------------------------

class _ConstantAgent:
    """Always returns a fixed reply, no confirmation code."""

    def __init__(self, reply: str = "Hello from stub.") -> None:
        self._reply = reply

    def handle_message(self, session_id: str, message: str) -> dict:
        return {"reply": self._reply, "metadata": {"confirmation_code": None}}


class _ErrorAgent:
    """Always raises an exception — for testing the global error handler."""

    def handle_message(self, session_id: str, message: str) -> dict:
        raise RuntimeError("Something went badly wrong! DB path: /secret/data.db traceback follows")


class _EchoSessionAgent:
    """Echoes the session_id back so multi-turn cookie tests can verify it."""

    def __init__(self) -> None:
        self._sessions: dict = {}

    def handle_message(self, session_id: str, message: str) -> dict:
        count = self._sessions.get(session_id, 0) + 1
        self._sessions[session_id] = count
        return {
            "reply": f"turn {count} session {session_id[:8]}",
            "metadata": {"confirmation_code": None},
        }


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def stub_app():
    """App with a constant stub agent — no DB needed."""
    from app.main import create_app
    app = create_app(agent=_ConstantAgent())
    return app


@pytest.fixture()
def stub_client(stub_app):
    with TestClient(stub_app) as c:
        yield c


@pytest.fixture()
def real_app(tmp_path):
    """App with the real F01+F02 stack on a temp DB."""
    from app.agent import build_agent
    from app.main import create_app

    settings, _clock, tools = seam.build_stack(str(tmp_path / "api_test.db"))
    agent = build_agent(tools)
    app = create_app(settings=settings, agent=agent)
    return app


@pytest.fixture()
def real_client(real_app):
    with TestClient(real_app) as c:
        yield c


# ---------------------------------------------------------------------------
# GET / — serves the UI
# ---------------------------------------------------------------------------

class TestIndex:
    def test_returns_200(self, stub_client):
        r = stub_client.get("/")
        assert r.status_code == 200

    def test_content_type_html(self, stub_client):
        r = stub_client.get("/")
        assert "text/html" in r.headers.get("content-type", "")

    def test_contains_bella_vista_branding(self, stub_client):
        r = stub_client.get("/")
        assert "Bella Vista" in r.text

    def test_no_permissive_cors(self, stub_client):
        r = stub_client.get("/")
        acao = r.headers.get("access-control-allow-origin", "")
        assert acao != "*", "Permissive CORS ('*') must not be set"


# ---------------------------------------------------------------------------
# GET /health
# ---------------------------------------------------------------------------

class TestHealth:
    def test_returns_ok(self, stub_client):
        r = stub_client.get("/health")
        assert r.status_code == 200
        body = r.json()
        # An injected (ready) agent reports healthy with the richer contract.
        assert body["status"] == "ok"
        assert body["database"] == "ok"
        assert body["agent_ready"] is True

    def test_reports_agent_provider_and_model(self, stub_client):
        r = stub_client.get("/health")
        body = r.json()
        assert body["agent_provider"] == "openai"
        assert "model" in body

    def test_no_permissive_cors(self, stub_client):
        r = stub_client.get("/health")
        acao = r.headers.get("access-control-allow-origin", "")
        assert acao != "*", "Permissive CORS ('*') must not be set"


# ---------------------------------------------------------------------------
# POST /chat — input validation
# ---------------------------------------------------------------------------

class TestChatValidation:
    def test_empty_string_is_rejected(self, stub_client):
        r = stub_client.post("/chat", json={"message": ""})
        assert r.status_code in (400, 422), f"Expected 4xx, got {r.status_code}"

    def test_whitespace_only_is_rejected(self, stub_client):
        r = stub_client.post("/chat", json={"message": "   "})
        assert r.status_code in (400, 422), f"Expected 4xx, got {r.status_code}"

    def test_oversized_message_is_rejected(self, stub_client):
        # Default max_chat_msg_len is 2000
        r = stub_client.post("/chat", json={"message": "a" * 2001})
        assert r.status_code == 400, f"Expected 400, got {r.status_code}"
        body = r.json()
        assert "error" in body

    def test_empty_rejection_is_not_500(self, stub_client):
        r = stub_client.post("/chat", json={"message": ""})
        assert r.status_code != 500

    def test_oversized_rejection_is_not_500(self, stub_client):
        r = stub_client.post("/chat", json={"message": "x" * 3000})
        assert r.status_code != 500

    def test_empty_rejection_has_json_body(self, stub_client):
        r = stub_client.post("/chat", json={"message": ""})
        # Should be parseable JSON with an error field
        try:
            body = r.json()
        except Exception:
            pytest.fail("Response body is not JSON")
        assert "error" in body or "detail" in body, f"No error field in: {body}"

    def test_missing_message_field_is_rejected(self, stub_client):
        r = stub_client.post("/chat", json={})
        assert r.status_code in (400, 422)

    def test_valid_message_returns_200(self, stub_client):
        r = stub_client.post("/chat", json={"message": "Hello"})
        assert r.status_code == 200

    def test_valid_response_shape(self, stub_client):
        r = stub_client.post("/chat", json={"message": "Hello"})
        body = r.json()
        assert "reply" in body
        assert "session_id" in body
        assert "metadata" in body
        assert "confirmation_code" in body["metadata"]

    def test_no_permissive_cors_on_chat(self, stub_client):
        r = stub_client.post("/chat", json={"message": "Hello"})
        acao = r.headers.get("access-control-allow-origin", "")
        assert acao != "*", "Permissive CORS ('*') must not be set on /chat"


# ---------------------------------------------------------------------------
# POST /chat — session cookie
# ---------------------------------------------------------------------------

class TestChatSession:
    def test_sets_bv_session_cookie(self, stub_client):
        r = stub_client.post("/chat", json={"message": "Hello"})
        assert r.status_code == 200
        assert "bv_session" in r.cookies

    def test_cookie_is_httponly(self, stub_client):
        """TestClient exposes cookie attributes via the underlying httpx cookies."""
        r = stub_client.post("/chat", json={"message": "Hello"})
        # httpx/requests cookies store Set-Cookie header; verify httponly from headers
        set_cookie = r.headers.get("set-cookie", "")
        assert "httponly" in set_cookie.lower(), f"Cookie not HttpOnly: {set_cookie}"

    def test_cookie_samesite_lax(self, stub_client):
        r = stub_client.post("/chat", json={"message": "Hello"})
        set_cookie = r.headers.get("set-cookie", "")
        assert "samesite=lax" in set_cookie.lower(), f"Cookie not SameSite=Lax: {set_cookie}"

    def test_session_id_in_response_body(self, stub_client):
        r = stub_client.post("/chat", json={"message": "Hello"})
        body = r.json()
        assert body["session_id"]

    def test_multi_turn_same_cookie_same_session(self, real_client):
        """Two requests on the same TestClient share the bv_session cookie
        and continue the same dialogue (real agent, temp DB)."""
        r1 = real_client.post("/chat", json={"message": "I'd like to book a table"})
        assert r1.status_code == 200
        session_id_1 = r1.json()["session_id"]

        r2 = real_client.post("/chat", json={"message": "party of 2"})
        assert r2.status_code == 200
        session_id_2 = r2.json()["session_id"]

        # Same session should be used across turns
        assert session_id_1 == session_id_2, (
            "Session ID changed between turns — cookie not being sent/read correctly"
        )

        # The second reply should advance the conversation (ask for date/time,
        # not restart from the greeting)
        reply2 = r2.json()["reply"].lower()
        # The agent should NOT ask for party size again since we just gave it
        assert "party" not in reply2 or "2" in reply2 or "date" in reply2 or "time" in reply2, (
            f"Agent seems to have lost session state: {reply2}"
        )


# ---------------------------------------------------------------------------
# POST /chat — global error handler (no stack trace leak)
# ---------------------------------------------------------------------------

class TestErrorHandler:
    def test_raised_exception_returns_500_not_crash(self):
        """An agent that raises should yield a safe 500 JSON, not a 500 stack trace."""
        from app.main import create_app
        app = create_app(agent=_ErrorAgent())
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post("/chat", json={"message": "Hello"})
        assert r.status_code == 500

    def test_no_stack_trace_in_error_response(self):
        """Error response body must not contain Python traceback text or DB paths."""
        from app.main import create_app
        app = create_app(agent=_ErrorAgent())
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post("/chat", json={"message": "Hello"})
        body = r.text
        # No traceback markers
        assert "Traceback" not in body, "Stack trace leaked in error response"
        assert "traceback" not in body.lower(), "Stack trace leaked in error response"
        # No DB path
        assert "/secret/" not in body, "DB path leaked in error response"
        assert ".db" not in body.lower() or "error" in r.json(), (
            "DB path may have leaked"
        )

    def test_error_response_is_json(self):
        from app.main import create_app
        app = create_app(agent=_ErrorAgent())
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post("/chat", json={"message": "Hello"})
        assert "application/json" in r.headers.get("content-type", "")
        body = r.json()
        assert "error" in body, f"No 'error' key in: {body}"

    def test_error_message_is_user_safe(self):
        from app.main import create_app
        app = create_app(agent=_ErrorAgent())
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post("/chat", json={"message": "Hello"})
        body = r.json()
        error_msg = body.get("error", "")
        # Should not contain the exception message text with internal paths
        assert "badly wrong" not in error_msg, f"Internal error text leaked: {error_msg}"
        assert "/secret/" not in error_msg, f"DB path leaked: {error_msg}"


# ---------------------------------------------------------------------------
# GET /reservations/{code} — read-only tracker lookup
# ---------------------------------------------------------------------------

class TestReservationLookup:
    def test_found_returns_view_model(self, real_client):
        r = real_client.get("/reservations/BV-DEMO")
        assert r.status_code == 200
        rsv = r.json()["reservation"]
        assert rsv["confirmation_code"] == "BV-DEMO"
        assert rsv["guest_name"] == "Alex Rivera"
        assert rsv["party_size"] == 4
        assert rsv["status"] == "confirmed"
        # Server-formatted display strings are present for the UI.
        assert rsv["date_display"] and rsv["time_display"]

    def test_phone_is_returned_in_full(self, real_client):
        r = real_client.get("/reservations/BV-DEMO")
        rsv = r.json()["reservation"]
        # Phone masking is disabled: the full seeded phone is returned.
        assert rsv["phone"] == "555-0123"

    def test_code_is_case_insensitive(self, real_client):
        r = real_client.get("/reservations/bv-demo")
        assert r.status_code == 200
        assert r.json()["reservation"]["confirmation_code"] == "BV-DEMO"

    def test_unknown_code_returns_404(self, real_client):
        r = real_client.get("/reservations/BV-NOPE")
        assert r.status_code == 404
        assert "error" in r.json()

    def test_overlong_code_returns_404_not_500(self, real_client):
        r = real_client.get("/reservations/" + "A" * 200)
        assert r.status_code in (404, 414, 422)

    def test_lookup_does_not_set_session_cookie(self, real_client):
        # Pure read — it should not mint or mutate session state.
        r = real_client.get("/reservations/BV-DEMO")
        assert "bv_session" not in r.cookies
