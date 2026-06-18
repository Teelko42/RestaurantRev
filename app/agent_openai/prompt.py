"""Loads the static developer instructions for the Bella Vista OpenAI agent.

The full prompt lives in ``prompts/reservation_agent.md`` (reviewable, not buried
in a route handler). It is loaded once at import time. The dynamic, per-turn
runtime context (current date, draft, pending action, rules, transcript) is built
separately by the orchestrator and injected as a clearly-delimited block — never
mixed into these static instructions.
"""
from __future__ import annotations

import os

_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "prompts", "reservation_agent.md")


def load_developer_instructions() -> str:
    """Return the static Bella Vista developer/system instructions."""
    with open(_PROMPT_PATH, "r", encoding="utf-8") as fh:
        return fh.read().strip()


# Loaded once; the file is small and static for the process lifetime.
DEVELOPER_INSTRUCTIONS: str = load_developer_instructions()
