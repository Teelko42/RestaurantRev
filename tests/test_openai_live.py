"""Optional LIVE smoke test against the real OpenAI Responses API.

Skipped by default. Opt in with a real key AND the explicit flag:

    RUN_OPENAI_LIVE_TESTS=1 OPENAI_API_KEY=sk-... \
        .venv/Scripts/python.exe -m pytest tests/test_openai_live.py -q

It makes the smallest practical request (a greeting — no reservation mutation, so
no demo data is created) and verifies the configured model responds through the
production orchestrator with a non-empty reply.
"""
from __future__ import annotations

import os

import pytest

RUN = os.environ.get("RUN_OPENAI_LIVE_TESTS") == "1" and bool(os.environ.get("OPENAI_API_KEY"))

pytestmark = pytest.mark.skipif(
    not RUN,
    reason="Live OpenAI test disabled. Set RUN_OPENAI_LIVE_TESTS=1 and OPENAI_API_KEY to enable.",
)


def test_live_greeting_round_trips(tmp_path):
    from app.agent_openai import build_openai_agent
    from app.config import Settings
    from app.clock import SystemClock
    from app.tools import build_tools

    settings = Settings.from_env()
    assert settings.agent_ready, "OPENAI_API_KEY must be set for the live test"
    tools = build_tools(settings, SystemClock())
    agent = build_openai_agent(tools, settings)  # real SDK client
    assert agent.is_ready

    result = agent.handle_message("live-smoke", "Hi! What can you help me with?")
    assert isinstance(result["reply"], str) and result["reply"].strip()
    # A greeting must not have created a reservation.
    assert result["metadata"]["confirmation_code"] is None
