"""OpenAI-powered conversation orchestrator for Bella Vista.

This package replaces the deterministic state machine (``app.agent``) as the
PRODUCTION conversation path. The OpenAI model decides what to say and which
reservation tools to call; the existing service layer remains the sole authority
for validation, table allocation, transactions, and persistence.

Public entry point:
    build_openai_agent(tools, settings, client=None) -> OpenAIAgent
"""
from __future__ import annotations

from app.agent_openai.orchestrator import OpenAIAgent, build_openai_agent

__all__ = ["OpenAIAgent", "build_openai_agent"]
