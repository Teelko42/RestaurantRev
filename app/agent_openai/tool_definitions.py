"""Strict OpenAI function-tool definitions for the reservation agent.

These are the ONLY tools the model can call. Each is a strict function tool
(``strict: true``, ``additionalProperties: false``, every property required;
optional values are nullable). Numeric/length bounds are intentionally omitted
from the wire schema (not universally supported under strict mode) — the
dispatcher and service layer re-validate everything.

The dispatcher maps these names to the existing authoritative ``Tools`` service.
No SQL, shell, filesystem, web, or general-purpose tool is exposed.
"""
from __future__ import annotations

from typing import Any, Dict, List

# Allowlist of callable tool names. The dispatcher rejects anything not here.
ALLOWED_TOOLS = frozenset(
    {
        "check_availability",
        "create_reservation",
        "get_reservation",
        "find_reservations",
        "modify_reservation",
        "cancel_reservation",
    }
)


def _fn(name: str, description: str, properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "strict": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": required,
        },
    }


_DATE = {"type": "string", "description": "Date as YYYY-MM-DD in the restaurant timezone."}
_TIME = {"type": "string", "description": "Time as 24-hour HH:MM in the restaurant timezone."}
_PARTY = {"type": "integer", "description": "Party size (whole number of guests)."}
_CODE = {"type": "string", "description": "Confirmation code, e.g. BV-A4F2."}


def tool_definitions() -> List[Dict[str, Any]]:
    """Return the list of strict function-tool definitions for responses.create."""
    return [
        _fn(
            "check_availability",
            "Check whether Bella Vista can seat a party at an exact date and time, "
            "and return verified nearby alternative times when it cannot. Call this "
            "before telling a guest a slot is available.",
            {"date": _DATE, "time": _TIME, "party_size": _PARTY},
            ["date", "time", "party_size"],
        ),
        _fn(
            "create_reservation",
            "Create and persist a new reservation. Re-checks availability and "
            "allocates tables atomically; fails if the slot is unavailable or any "
            "business rule is violated. Only say a booking is confirmed after this "
            "returns ok=true, and use the exact confirmation code it returns.",
            {
                "date": _DATE,
                "time": _TIME,
                "party_size": _PARTY,
                "guest_name": {"type": "string", "description": "Guest's name for the reservation."},
                "phone": {"type": "string", "description": "Guest's contact phone number."},
                "notes": {
                    "type": ["string", "null"],
                    "description": "Optional special requests/occasions, or null. Recorded as a request, not a guarantee.",
                },
            },
            ["date", "time", "party_size", "guest_name", "phone", "notes"],
        ),
        _fn(
            "get_reservation",
            "Look up a single reservation by its confirmation code. Returns the "
            "reservation or a not_found error.",
            {"confirmation_code": _CODE},
            ["confirmation_code"],
        ),
        _fn(
            "find_reservations",
            "Find confirmed reservations by guest name and date when the guest does "
            "not have their confirmation code. Returns 0, 1, or several matches; if "
            "several, ask the guest for the confirmation code to disambiguate.",
            {
                "guest_name": {"type": "string", "description": "Guest name to search for."},
                "date": _DATE,
            },
            ["guest_name", "date"],
        ),
        _fn(
            "modify_reservation",
            "Change one or more fields of an existing reservation. Re-validates and "
            "re-allocates the new slot atomically; a failed change leaves the "
            "original reservation untouched. Pass null for any field you are not "
            "changing. Only say it changed after this returns ok=true.",
            {
                "confirmation_code": _CODE,
                "date": {"type": ["string", "null"], "description": "New date YYYY-MM-DD, or null to keep."},
                "time": {"type": ["string", "null"], "description": "New time HH:MM, or null to keep."},
                "party_size": {"type": ["integer", "null"], "description": "New party size, or null to keep."},
                "guest_name": {"type": ["string", "null"], "description": "New guest name, or null to keep."},
                "phone": {"type": ["string", "null"], "description": "New phone, or null to keep."},
                "notes": {"type": ["string", "null"], "description": "New notes, or null to keep existing."},
            },
            ["confirmation_code", "date", "time", "party_size", "guest_name", "phone", "notes"],
        ),
        _fn(
            "cancel_reservation",
            "Cancel an existing reservation and release its slot. The server "
            "requires explicit guest confirmation: the first call returns "
            "confirmation_required with the reservation summary; it executes only "
            "after the guest explicitly confirms on a later turn.",
            {"confirmation_code": _CODE},
            ["confirmation_code"],
        ),
    ]
