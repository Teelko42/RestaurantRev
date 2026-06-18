"""Allowlisted tool dispatcher — the only bridge from the model to the service.

Responsibilities:
  * Reject unknown tool names, malformed JSON, extra/missing fields, bad types.
  * Validate & normalize arguments through typed schemas, then call the existing
    authoritative ``Tools`` service (which re-validates everything).
  * Wrap every result in a stable envelope ``{"ok", "data", "error"}`` with NO raw
    exceptions, SQL, DB paths, or secrets, and a compact view of reservations.
  * Enforce mutation safety the model cannot bypass:
      - server-side, session-bound cancellation confirmation gate;
      - per-turn idempotency for create/modify/cancel.
  * Update the authoritative UI snapshot on the session from real tool results.

Transient, one-turn signals (which tool ran, the slot checked, a resolved
reservation, a committed-mutation fallback) are recorded on a :class:`TurnContext`
owned by the orchestrator, keeping the persisted session snapshot clean.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, ValidationError

from app.agent_openai.tool_definitions import ALLOWED_TOOLS
from app.parsing import is_affirmative, is_negative

log = logging.getLogger(__name__)

# How long a staged cancellation stays valid for (seconds).
CANCEL_PENDING_TTL = 600.0


# ---------------------------------------------------------------------------
# Per-turn transient context (owned by the orchestrator)
# ---------------------------------------------------------------------------

@dataclass
class TurnContext:
    turn_id: str
    raw_user: str
    now: float
    tool_calls: int = 0
    checked: Optional[Dict[str, Any]] = None            # {date,time,party_size} actually checked
    resolved_reservation: Optional[Dict[str, Any]] = None  # last get/find single match (masked)
    intent_hint: Optional[str] = None                   # book|modify|cancel set by a tool
    created_code: Optional[str] = None                  # code from a successful create this turn
    # Deterministic fallback if the model call fails AFTER a commit this turn.
    committed_reply: Optional[str] = None
    committed_event: Optional[str] = None               # booked|modified|cancelled


# ---------------------------------------------------------------------------
# Argument schemas (extra fields forbidden -> strict rejection)
# ---------------------------------------------------------------------------

class _CheckArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str
    time: str
    party_size: int


class _CreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str
    time: str
    party_size: int
    guest_name: str
    phone: str
    notes: Optional[str] = None


class _GetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_code: str


class _FindArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    guest_name: str
    date: str


class _ModifyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_code: str
    date: Optional[str] = None
    time: Optional[str] = None
    party_size: Optional[int] = None
    guest_name: Optional[str] = None
    phone: Optional[str] = None
    notes: Optional[str] = None


class _CancelArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_code: str


# ---------------------------------------------------------------------------
# Envelope + formatting helpers
# ---------------------------------------------------------------------------

def _ok(data: Any) -> Dict[str, Any]:
    return {"ok": True, "data": data, "error": None}


def _err(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    error = {"code": code, "message": message}
    error.update(extra)
    return {"ok": False, "data": None, "error": error}


def _compact(r: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A compact, model-facing view of a reservation dict (phone in full)."""
    if not r:
        return None
    return {
        "confirmation_code": r.get("confirmation_code"),
        "date": r.get("date"),
        "time": r.get("time"),
        "party_size": r.get("party_size"),
        "guest_name": r.get("guest_name"),
        "phone": r.get("phone") or None,
        "notes": r.get("notes") or "",
        "status": r.get("status"),
    }


def _args_key(op: str, args: Dict[str, Any]) -> str:
    blob = json.dumps(args, sort_keys=True, default=str)
    return f"{op}:{hashlib.sha256(blob.encode()).hexdigest()[:16]}"


_DATE_RE = __import__("re").compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = __import__("re").compile(r"^\d{2}:\d{2}$")


def _bad_format(date: Optional[str], time: Optional[str]) -> Optional[str]:
    if date is not None and not _DATE_RE.match(date):
        return f"date must be YYYY-MM-DD (got {date!r})"
    if time is not None and not _TIME_RE.match(time):
        return f"time must be 24-hour HH:MM (got {time!r})"
    return None


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

class ToolDispatcher:
    """Routes validated tool calls to the authoritative reservation service."""

    def __init__(self, tools: Any) -> None:
        self._tools = tools

    def dispatch(
        self,
        name: str,
        arguments: str,
        session: Any,
        turn: TurnContext,
    ) -> Dict[str, Any]:
        """Validate and execute one tool call; return a result envelope.

        Never raises: every failure becomes a safe ``{"ok": false, "error": ...}``.
        """
        turn.tool_calls += 1

        if name not in ALLOWED_TOOLS:
            log.warning("tool dispatch rejected unknown tool name=%r", name)
            return _err("unknown_tool", f"Unknown tool: {name}.")

        try:
            args = json.loads(arguments) if arguments and arguments.strip() else {}
        except (json.JSONDecodeError, TypeError):
            log.info("tool=%s rejected malformed JSON arguments", name)
            return _err("invalid_arguments", "Tool arguments were not valid JSON.")
        if not isinstance(args, dict):
            return _err("invalid_arguments", "Tool arguments must be a JSON object.")

        try:
            handler = getattr(self, f"_do_{name}")
            return handler(args, session, turn)
        except ValidationError as exc:
            log.info("tool=%s argument validation failed: %s", name, _safe_validation(exc))
            return _err("invalid_arguments", f"Invalid arguments for {name}: {_safe_validation(exc)}")
        except Exception:  # noqa: BLE001 — never leak a trace to the model
            log.exception("tool=%s raised an unexpected error", name)
            return _err("tool_error", "The reservation system had a problem handling that.")

    # ------------------------------------------------------------------ #
    # check_availability                                                  #
    # ------------------------------------------------------------------ #

    def _do_check_availability(self, args: Dict[str, Any], session: Any, turn: TurnContext) -> Dict[str, Any]:
        a = _CheckArgs(**args)
        fmt = _bad_format(a.date, a.time)
        if fmt:
            return _err("invalid_arguments", fmt)

        result = self._tools.check_availability(a.date, a.time, a.party_size)
        turn.intent_hint = "book" if turn.intent_hint is None else turn.intent_hint
        turn.checked = {"date": a.date, "time": a.time, "party_size": a.party_size}

        session.avail_checked = True
        session.avail_ok = bool(result["available"])
        session.avail_alternatives = list(result.get("alternatives", []))

        return _ok({
            "available": session.avail_ok,
            "date": a.date,
            "time": a.time,
            "party_size": a.party_size,
            "alternatives": [{"date": x["date"], "time": x["time"]} for x in session.avail_alternatives],
        })

    # ------------------------------------------------------------------ #
    # create_reservation                                                  #
    # ------------------------------------------------------------------ #

    def _do_create_reservation(self, args: Dict[str, Any], session: Any, turn: TurnContext) -> Dict[str, Any]:
        a = _CreateArgs(**args)
        fmt = _bad_format(a.date, a.time)
        if fmt:
            return _err("invalid_arguments", fmt)

        key = _args_key("create", a.model_dump())
        cached = session.mutation_cache.get(key)
        if cached is not None:
            return cached  # idempotent: same create, same turn

        result = self._tools.create_reservation(
            date=a.date, time=a.time, party_size=a.party_size,
            guest_name=a.guest_name, phone=a.phone, notes=a.notes or "",
        )
        turn.intent_hint = "book"

        if result["ok"]:
            rsv = result["reservation"]
            session.last_reservation = rsv
            session.last_action = "confirmed"
            session.last_event = "booked"
            # Booking complete — clear the working draft and availability.
            session.draft = {"date": None, "time": None, "party_size": None,
                             "guest_name": None, "phone": None, "notes": ""}
            session.avail_checked = False
            session.avail_ok = False
            session.avail_alternatives = []
            session.pending_confirm = None
            turn.intent_hint = None
            turn.created_code = rsv["confirmation_code"]
            turn.committed_event = "booked"
            turn.committed_reply = _deterministic_booked(rsv)
            env = _ok(_compact(rsv))
        else:
            ec = result.get("error_code") or "unavailable"
            extra: Dict[str, Any] = {}
            if ec == "unavailable":
                # surface real alternatives if the service offered any
                avail = self._tools.check_availability(a.date, a.time, a.party_size)
                alts = avail.get("alternatives", [])
                session.avail_checked = True
                session.avail_ok = False
                session.avail_alternatives = list(alts)
                if alts:
                    extra["alternatives"] = [x["time"] for x in alts]
            env = _err(ec, result.get("message", "Could not create the reservation."), **extra)

        session.mutation_cache[key] = env
        return env

    # ------------------------------------------------------------------ #
    # get_reservation                                                     #
    # ------------------------------------------------------------------ #

    def _do_get_reservation(self, args: Dict[str, Any], session: Any, turn: TurnContext) -> Dict[str, Any]:
        a = _GetArgs(**args)
        r = self._tools.get_reservation(a.confirmation_code)
        if r is None:
            return _err("not_found", f"No reservation found for code {a.confirmation_code}.")
        turn.resolved_reservation = r
        # Make the resolved reservation available to a follow-up modify flow.
        session.mod_code = r["confirmation_code"]
        session.mod_reservation = r
        if session.mod_changes is None:
            session.mod_changes = {}
        return _ok(_compact(r))

    # ------------------------------------------------------------------ #
    # find_reservations                                                   #
    # ------------------------------------------------------------------ #

    def _do_find_reservations(self, args: Dict[str, Any], session: Any, turn: TurnContext) -> Dict[str, Any]:
        a = _FindArgs(**args)
        fmt = _bad_format(a.date, None)
        if fmt:
            return _err("invalid_arguments", fmt)
        results = self._tools.lookup_by_name_and_date(a.guest_name, a.date)
        if len(results) == 1:
            r = results[0]
            turn.resolved_reservation = r
            session.mod_code = r["confirmation_code"]
            session.mod_reservation = r
            if session.mod_changes is None:
                session.mod_changes = {}
        return _ok({
            "count": len(results),
            "matches": [_compact(r) for r in results],
        })

    # ------------------------------------------------------------------ #
    # modify_reservation                                                  #
    # ------------------------------------------------------------------ #

    def _do_modify_reservation(self, args: Dict[str, Any], session: Any, turn: TurnContext) -> Dict[str, Any]:
        a = _ModifyArgs(**args)
        fmt = _bad_format(a.date, a.time)
        if fmt:
            return _err("invalid_arguments", fmt)

        changes: Dict[str, Any] = {}
        for k in ("date", "time", "party_size", "guest_name", "phone", "notes"):
            v = getattr(a, k)
            if v is not None:
                changes[k] = v
        if not changes:
            return _err("invalid_arguments", "No changes were provided to modify.")

        key = _args_key("modify", {"code": a.confirmation_code, **changes})
        cached = session.mutation_cache.get(key)
        if cached is not None:
            return cached

        before = self._tools.get_reservation(a.confirmation_code)
        result = self._tools.modify_reservation(a.confirmation_code, changes)
        turn.intent_hint = "modify"

        if result["ok"]:
            rsv = result["reservation"]
            session.last_reservation = rsv
            session.last_action = "modified"
            session.last_event = "modified"
            session.last_changes = {"before": before, "changes": changes}
            session.mod_code = None
            session.mod_reservation = None
            session.mod_changes = None
            session.avail_checked = False
            session.avail_ok = False
            session.avail_alternatives = []
            session.pending_confirm = None
            turn.intent_hint = None
            turn.committed_event = "modified"
            turn.committed_reply = _deterministic_modified(rsv)
            env = _ok(_compact(rsv))
        else:
            ec = result.get("error_code") or "unavailable"
            extra = {}
            if ec == "unavailable":
                env = _err(ec, result.get("message", "That change is not available."))
            else:
                env = _err(ec, result.get("message", "Could not modify the reservation."), **extra)

        session.mutation_cache[key] = env
        return env

    # ------------------------------------------------------------------ #
    # cancel_reservation — server-enforced confirmation gate              #
    # ------------------------------------------------------------------ #

    def _do_cancel_reservation(self, args: Dict[str, Any], session: Any, turn: TurnContext) -> Dict[str, Any]:
        a = _CancelArgs(**args)
        code = a.confirmation_code.strip().upper()

        # Idempotency: a successful cancel for this code this turn returns the
        # original result instead of cancelling/erroring twice.
        key = _args_key("cancel", {"code": code})
        cached = session.mutation_cache.get(key)
        if cached is not None:
            return cached

        r = self._tools.get_reservation(code)
        if r is None:
            return _err("not_found", f"No reservation found for code {code}.")
        if r["status"] == "cancelled":
            return _err("already_cancelled", f"Reservation {code} is already cancelled.",
                        reservation=_compact(r))

        turn.intent_hint = "cancel"
        turn.resolved_reservation = r

        affirmative = is_affirmative(turn.raw_user) and not is_negative(turn.raw_user)
        staged_prev_turn = (
            session.pending_cancel is not None
            and session.pending_cancel.get("code") == code
            and session.pending_cancel.get("expires_at", 0) > turn.now
            and session.pending_cancel.get("staged_turn") != turn.turn_id
        )

        if not (staged_prev_turn and affirmative):
            # Stage (or refresh) the pending cancellation and require explicit
            # confirmation on a SUBSEQUENT turn. A model-supplied flag is never
            # sufficient — we gate on the staged pending + the raw user turn.
            session.pending_cancel = {
                "code": code,
                "expires_at": turn.now + CANCEL_PENDING_TTL,
                "staged_turn": turn.turn_id,
            }
            session.cancel_code = code
            session.cancel_reservation = r
            log.info("tool=cancel_reservation gate=confirmation_required code=%s", code)
            return _err(
                "confirmation_required",
                "Explicit guest confirmation is required before cancelling. "
                "Summarize the reservation and ask the guest to confirm.",
                reservation=_compact(r),
            )

        # Gate satisfied — execute.
        result = self._tools.cancel_reservation(code)
        if result["ok"]:
            rsv = result["reservation"]
            session.last_reservation = rsv
            session.last_action = "cancelled"
            session.last_event = "cancelled"
            session.clear_cancel()
            turn.intent_hint = None
            turn.committed_event = "cancelled"
            turn.committed_reply = _deterministic_cancelled(code)
            env = _ok(_compact(rsv))
        else:
            ec = result.get("error_code") or "tool_error"
            env = _err(ec, result.get("message", "Could not cancel the reservation."))
        session.mutation_cache[key] = env
        return env


# ---------------------------------------------------------------------------
# Deterministic guest-safe replies (used only when the post-commit model call
# fails — we must NOT retry the committed mutation).
# ---------------------------------------------------------------------------

def _deterministic_booked(rsv: Dict[str, Any]) -> str:
    from app.agent import _fmt_date_safe, _fmt_time
    return (
        f"Confirmed! Your reservation at Bella Vista is set for {rsv['guest_name']}, "
        f"party of {rsv['party_size']}, on {_fmt_date_safe(rsv['date'])} at "
        f"{_fmt_time(rsv['time'])}. Your confirmation code is {rsv['confirmation_code']}."
    )


def _deterministic_modified(rsv: Dict[str, Any]) -> str:
    from app.agent import _fmt_date_safe, _fmt_time
    return (
        f"Done — reservation {rsv['confirmation_code']} has been updated: "
        f"{rsv['guest_name']}, party of {rsv['party_size']}, on "
        f"{_fmt_date_safe(rsv['date'])} at {_fmt_time(rsv['time'])}."
    )


def _deterministic_cancelled(code: str) -> str:
    return (
        f"Done — reservation {code} has been cancelled. "
        "We hope to see you at Bella Vista another time!"
    )


def _safe_validation(exc: ValidationError) -> str:
    """A short, secret-free summary of a pydantic validation error."""
    try:
        parts = []
        for e in exc.errors()[:3]:
            loc = ".".join(str(x) for x in e.get("loc", ()))
            parts.append(f"{loc}: {e.get('msg', 'invalid')}")
        return "; ".join(parts) or "invalid arguments"
    except Exception:  # noqa: BLE001
        return "invalid arguments"
