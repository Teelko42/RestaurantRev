"""Tests for the human-like response delay.

The delay model is unit-tested as a pure function; the route behavior is tested
on both the production path (delay applied) and the injected-agent path (no
delay, so the suite stays fast).
"""
from __future__ import annotations

import random
import time

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import compute_response_delay, create_app


def _settings(**kw):
    base = dict(
        response_delay_enabled=True, response_delay_base=0.5,
        response_delay_per_char=0.018, response_delay_min=0.4,
        response_delay_max=2.5, response_delay_jitter=0.2,
    )
    base.update(kw)
    return Settings(**base)


# ---------------------------------------------------------------------------
# Pure delay function
# ---------------------------------------------------------------------------

def test_delay_zero_when_disabled():
    s = _settings(response_delay_enabled=False)
    assert compute_response_delay("a very long reply " * 50, s) == 0.0


def test_delay_within_bounds_across_seeds():
    s = _settings()
    for seed in range(200):
        rng = random.Random(seed)
        for reply in ["", "ok", "How many people will be dining?", "x" * 500]:
            d = compute_response_delay(reply, s, rng=rng)
            assert s.response_delay_min <= d <= s.response_delay_max


def test_delay_scales_with_length():
    # Deterministic: no jitter -> longer reply takes at least as long.
    s = _settings(response_delay_jitter=0.0)
    short = compute_response_delay("hi", s)
    long = compute_response_delay("x" * 80, s)
    assert long > short
    assert short >= s.response_delay_min


def test_delay_caps_at_max():
    s = _settings(response_delay_jitter=0.0)
    assert compute_response_delay("x" * 10000, s) == s.response_delay_max


# ---------------------------------------------------------------------------
# Route behavior
# ---------------------------------------------------------------------------

def test_production_path_applies_delay(tmp_path):
    """create_app() with the real stack (agent=None) pauses before replying.

    The production path is now the OpenAI orchestrator; we inject a fake OpenAI
    client so the path is exercised without a network call or API key.
    """
    from tests.fixtures.fake_openai import ScriptedOpenAIClient, final
    s = _settings(
        db_path=str(tmp_path / "delay.db"),
        response_delay_base=0.15, response_delay_per_char=0.0,
        response_delay_min=0.15, response_delay_max=0.2, response_delay_jitter=0.0,
    )
    fake = ScriptedOpenAIClient(on_call=lambda kw: [final("Hello there!", intent="help")])
    app = create_app(settings=s, agent=None, openai_client=fake)  # real production stack
    with TestClient(app) as c:
        t0 = time.monotonic()
        r = c.post("/chat", json={"message": "hello"})
        elapsed = time.monotonic() - t0
    assert r.status_code == 200
    assert r.json()["reply"]
    assert elapsed >= 0.13, f"expected a ~0.15s delay, got {elapsed:.3f}s"


def test_injected_agent_skips_delay(tmp_path):
    """Even with a huge configured delay, an injected agent replies immediately."""
    s = _settings(
        db_path=str(tmp_path / "nodelay.db"),
        response_delay_base=3.0, response_delay_min=3.0,
        response_delay_max=3.0, response_delay_jitter=0.0,
    )

    class _Stub:
        def handle_message(self, session_id, message):
            return {"reply": "hi", "metadata": {"confirmation_code": None}}

    app = create_app(settings=s, agent=_Stub())
    with TestClient(app) as c:
        t0 = time.monotonic()
        r = c.post("/chat", json={"message": "x"})
        elapsed = time.monotonic() - t0
    assert r.status_code == 200
    assert elapsed < 1.0, f"injected agent should not delay, took {elapsed:.3f}s"
