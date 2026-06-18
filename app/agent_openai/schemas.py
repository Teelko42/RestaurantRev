"""Structured-output contract for the OpenAI agent's FINAL (non-tool) response.

The model must return JSON matching ``AGENT_OUTPUT_SCHEMA`` (enforced via the
Responses API Structured Outputs ``strict`` mode). The server treats every field
as a HINT:

  * ``reply`` is the guest-facing text (the only field shown to the user).
  * ``intent`` / ``phase`` inform the UI projection but never authorize a mutation.
  * ``draft`` is validated/normalized for DISPLAY only — tool results and the
    server session always override the model's proposed status.

The model can NEVER set a reservation to confirmed/modified/cancelled merely by
emitting that phase: those states are derived on the server from actual tool
results.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, ValidationError


INTENTS = ("book", "modify", "cancel", "lookup", "help", "out_of_scope", "unknown")
PHASES = (
    "idle", "collecting", "checking", "confirming", "confirmed",
    "modifying", "cancelling", "cancelled", "error",
)


# ---------------------------------------------------------------------------
# JSON Schema sent to the Responses API (text.format = json_schema, strict)
# ---------------------------------------------------------------------------
# Strict mode requires: every property listed in ``required`` and
# ``additionalProperties: false`` on every object. Optional values are expressed
# as nullable types. We deliberately omit min/max keywords (not universally
# supported under strict mode); the server validates ranges/formats itself.

_DRAFT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "date": {"type": ["string", "null"], "description": "Reservation date as YYYY-MM-DD, or null if unknown."},
        "time": {"type": ["string", "null"], "description": "Reservation time as 24-hour HH:MM, or null if unknown."},
        "party_size": {"type": ["integer", "null"], "description": "Number of guests, or null if unknown."},
        "guest_name": {"type": ["string", "null"], "description": "Guest name, or null if unknown."},
        "phone": {"type": ["string", "null"], "description": "Contact phone, or null if unknown."},
        "notes": {"type": ["string", "null"], "description": "Special requests/occasions, or null if none."},
        "confirmation_code": {"type": ["string", "null"], "description": "Existing reservation code under discussion, or null."},
    },
    "required": ["date", "time", "party_size", "guest_name", "phone", "notes", "confirmation_code"],
}

AGENT_OUTPUT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "reply": {"type": "string", "description": "The guest-facing message to display."},
        "intent": {"type": "string", "enum": list(INTENTS), "description": "Best-guess current intent."},
        "phase": {"type": "string", "enum": list(PHASES), "description": "Best-guess conversation phase."},
        "draft": _DRAFT_SCHEMA,
        "quick_replies": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Up to 3 short suggested guest replies (safe actions only).",
        },
    },
    "required": ["reply", "intent", "phase", "draft", "quick_replies"],
}


def text_format_param() -> Dict[str, Any]:
    """Return the ``text`` parameter for responses.create (structured output)."""
    return {
        "format": {
            "type": "json_schema",
            "name": "bella_vista_agent_reply",
            "schema": AGENT_OUTPUT_SCHEMA,
            "strict": True,
        }
    }


# ---------------------------------------------------------------------------
# Parsed, validated representation of the model's final structured output
# ---------------------------------------------------------------------------

class AgentDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date: Optional[str] = None
    time: Optional[str] = None
    party_size: Optional[int] = None
    guest_name: Optional[str] = None
    phone: Optional[str] = None
    notes: Optional[str] = None
    confirmation_code: Optional[str] = None


class AgentOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reply: str
    intent: str = "unknown"
    phase: str = "idle"
    draft: AgentDraft = AgentDraft()
    quick_replies: List[str] = []

    @classmethod
    def parse(cls, raw: Dict[str, Any]) -> "AgentOutput":
        """Validate a parsed JSON object into an AgentOutput.

        Coerces unknown intent/phase enum values to safe defaults rather than
        rejecting an otherwise-usable reply.
        """
        out = cls.model_validate(raw)
        if out.intent not in INTENTS:
            out.intent = "unknown"
        if out.phase not in PHASES:
            out.phase = "idle"
        return out
