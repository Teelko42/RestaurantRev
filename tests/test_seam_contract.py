"""Conductor-owned seam test — runs the CONTRACTS.md adversarial cases against
the REAL combined stack. F01-level cases run as soon as F01 lands; the agent
(case 4) and HTTP (notes-over-http) cases activate automatically once F02/F03
provide app.agent.build_agent and app.main.create_app.

This is the single end-to-end gate the conductor runs before accepting any seam
lane. Each case uses the ONE shared fixture in tests/fixtures/seam_contract.py.
"""
from __future__ import annotations

import pytest

from tests.fixtures import seam_contract as seam


def test_case1_notes_empty_string(tmp_path):
    _s, _c, tools = seam.build_stack(str(tmp_path / "c1.db"))
    seam.assert_notes_empty_string(tools)


def test_case2_exclude_self_reuses_tables(tmp_path):
    _s, _c, tools = seam.build_stack(str(tmp_path / "c2.db"))
    seam.assert_exclude_self_reuses_tables(tools)


def test_case3_alternatives_real_and_bounded(tmp_path):
    _s, _c, tools = seam.build_stack(str(tmp_path / "c3.db"))
    seam.assert_alternatives_real_and_bounded(tools)


def test_case5_double_cancel_safe(tmp_path):
    _s, _c, tools = seam.build_stack(str(tmp_path / "c5.db"))
    seam.assert_double_cancel_safe(tools)


def test_case4_confirmation_code_only_on_create_turn(tmp_path):
    """Activates once F02 ships app.agent.build_agent."""
    try:
        from app.agent import build_agent
    except Exception:
        pytest.skip("F02 agent not yet available")
    _s, _c, tools = seam.build_stack(str(tmp_path / "c4.db"))
    agent = build_agent(tools)
    seam.assert_confirmation_code_only_on_create_turn(agent)


def test_notes_empty_string_over_http(tmp_path):
    """Activates once F03 ships app.main.create_app."""
    try:
        from app.main import create_app
    except Exception:
        pytest.skip("F03 web app not yet available")
    try:
        from fastapi.testclient import TestClient
    except Exception:
        pytest.skip("TestClient unavailable")
    from app.agent import build_agent
    settings, _c, tools = seam.build_stack(str(tmp_path / "http.db"))
    agent = build_agent(tools)
    app = create_app(settings=settings, agent=agent)
    with TestClient(app) as client:
        seam.assert_notes_empty_string_over_http(client)
