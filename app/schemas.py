"""Pydantic models and domain exceptions for Bella Vista reservations.

The Reservation, AvailabilityResult, and ToolResult shapes defined here are
the contract shared with F02 (agent) and F03 (web). Field order and sentinel
values are pinned — see CONTRACTS.md.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, field_validator


# ---------------------------------------------------------------------------
# Domain exceptions — each maps to an error_code string in CONTRACTS.md
# ---------------------------------------------------------------------------

class DomainError(Exception):
    """Base class for recoverable domain errors."""
    error_code: str = "unknown"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ValidationError(DomainError):
    error_code = "validation_error"


class UnavailableError(DomainError):
    error_code = "unavailable"


class DuplicateGuestDateError(DomainError):
    error_code = "duplicate_guest_date"


class NotFoundError(DomainError):
    error_code = "not_found"


class AlreadyCancelledError(DomainError):
    error_code = "already_cancelled"

    def __init__(self, message: str, reservation: Optional["Reservation"] = None) -> None:
        super().__init__(message)
        self.reservation = reservation


class ConflictError(DomainError):
    error_code = "conflict"


# ---------------------------------------------------------------------------
# Serialized Reservation — exactly 9 keys, in CONTRACTS.md order
# ---------------------------------------------------------------------------

class Reservation(BaseModel):
    """Serialized reservation record. 9 keys, always in this order."""

    confirmation_code: str
    date: str
    time: str
    party_size: int
    guest_name: str
    phone: str
    notes: str = ""
    status: str
    created_at: str

    model_config = {"populate_by_name": True}

    def to_dict(self) -> Dict[str, Any]:
        """Return exactly the 9 public keys in contract order."""
        return {
            "confirmation_code": self.confirmation_code,
            "date": self.date,
            "time": self.time,
            "party_size": self.party_size,
            "guest_name": self.guest_name,
            "phone": self.phone,
            "notes": self.notes,
            "status": self.status,
            "created_at": self.created_at,
        }


def serialize_reservation(row: Any) -> Dict[str, Any]:
    """Convert a sqlite3.Row (or dict-like) to the canonical 9-key dict.

    Internal columns (phone_normalized, updated_at, etc.) are excluded.
    notes defaults to "" when the DB stores NULL (shouldn't happen but safe).
    """
    r = dict(row)
    return {
        "confirmation_code": r["confirmation_code"],
        "date": r["date"],
        "time": r["time"],
        "party_size": r["party_size"],
        "guest_name": r["guest_name"],
        "phone": r["phone"],
        "notes": r.get("notes") or "",
        "status": r["status"],
        "created_at": r["created_at"],
    }


# ---------------------------------------------------------------------------
# Alternative slot (within AvailabilityResult)
# ---------------------------------------------------------------------------

class Alternative(BaseModel):
    date: str
    time: str


# ---------------------------------------------------------------------------
# AvailabilityResult — return type of check_availability
# ---------------------------------------------------------------------------

class AvailabilityResult(BaseModel):
    available: bool
    date: str
    time: str
    party_size: int
    alternatives: List[Alternative] = []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "available": self.available,
            "date": self.date,
            "time": self.time,
            "party_size": self.party_size,
            "alternatives": [{"date": a.date, "time": a.time} for a in self.alternatives],
        }


# ---------------------------------------------------------------------------
# ToolResult — return type of create / modify / cancel
# ---------------------------------------------------------------------------

class ToolResult(BaseModel):
    ok: bool
    error_code: Optional[str] = None
    message: str
    reservation: Optional[Reservation] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "error_code": self.error_code,
            "message": self.message,
            "reservation": self.reservation.to_dict() if self.reservation else None,
        }
