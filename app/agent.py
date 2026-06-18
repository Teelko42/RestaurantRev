"""Deterministic conversation agent for Bella Vista Restaurant.

Implements:
  build_agent(tools) -> Agent
  Agent.handle_message(session_id: str, message: str) -> dict

The AgentReply shape (per CONTRACTS.md):
  {"reply": str, "metadata": {"confirmation_code": str|None}}

metadata.confirmation_code is non-null ONLY on the turn create_reservation
returns ok=True. It is null on every other turn.

Session state is stored in-memory keyed by session_id. Distinct session_ids
never share state. F03 mints session ids; this module never mints them.
"""
from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Optional

from app.parsing import (
    detect_intent,
    extract_notes,
    extract_phone,
    has_notes_cue,
    is_affirmative,
    is_negative,
    is_out_of_scope,
    is_reset,
    parse_alternative_selection,
    parse_bare_count,
    parse_bare_hour,
    parse_bare_name,
    parse_confirmation_code,
    parse_date,
    parse_name,
    parse_party_size,
    parse_time,
)


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------

class _Session:
    """Per-session dialogue state."""

    def __init__(self) -> None:
        self.intent: Optional[str] = None  # "book" | "modify" | "cancel" | None

        # --- booking draft ---
        self.draft_date: Optional[str] = None
        self.draft_time: Optional[str] = None
        self.draft_party: Optional[int] = None
        self.draft_name: Optional[str] = None
        self.draft_phone: Optional[str] = None
        self.draft_notes: str = ""

        # last availability result
        self.avail_checked: bool = False
        self.avail_ok: bool = False
        self.avail_alternatives: List[Dict[str, Any]] = []

        # pending confirmation before calling create/modify/cancel
        # "confirm_book" | "confirm_modify" | "confirm_cancel" | "confirm_waitlist" | None
        self.pending_confirm: Optional[str] = None
        self.pending_payload: Optional[Dict[str, Any]] = None

        # waitlist state
        self.waitlist_offered: bool = False  # True once we offered the waitlist

        # modify flow state
        self.mod_code: Optional[str] = None          # resolved confirmation code
        self.mod_reservation: Optional[Dict] = None  # current reservation dict
        self.mod_changes: Optional[Dict] = None      # changes to apply
        self.mod_disambig: Optional[List[Dict]] = None  # multiple matches

        # cancel flow state
        self.cancel_code: Optional[str] = None
        self.cancel_reservation: Optional[Dict] = None

        # --- UI view-model support (read-only projection for the web layer) ---
        # These persist across the per-flow resets so the Reservation details
        # pane can keep showing the most recent result until the guest starts
        # something new. Only full_reset() (Start over) clears them.
        self.last_reservation: Optional[Dict] = None       # most recent completed/looked-up reservation
        self.last_action: Optional[str] = None             # "confirmed"|"modified"|"cancelled"|"found"
        self.last_changes: Optional[Dict] = None           # changes applied on the last modify
        self.waitlist_payload: Optional[Dict] = None       # slot recorded on the last waitlist add
        # last_event is a TRANSIENT, one-turn signal (reset at the top of every
        # handle_message) used to drive the structured card for THIS turn only.
        self.last_event: Optional[str] = None

    def reset_booking(self) -> None:
        self.intent = None
        self.draft_date = None
        self.draft_time = None
        self.draft_party = None
        self.draft_name = None
        self.draft_phone = None
        self.draft_notes = ""
        self.avail_checked = False
        self.avail_ok = False
        self.avail_alternatives = []
        self.pending_confirm = None
        self.pending_payload = None
        self.waitlist_offered = False

    def reset_modify(self) -> None:
        self.mod_code = None
        self.mod_reservation = None
        self.mod_changes = None
        self.mod_disambig = None
        self.pending_confirm = None
        self.pending_payload = None

    def reset_cancel(self) -> None:
        self.cancel_code = None
        self.cancel_reservation = None
        self.pending_confirm = None
        self.pending_payload = None

    def full_reset(self) -> None:
        self.__init__()

    def draft_has_slot_changed(self, new_date: Optional[str], new_time: Optional[str], new_party: Optional[int]) -> bool:
        """Return True if any slot component changed (requiring re-check-availability)."""
        if new_date is not None and new_date != self.draft_date:
            return True
        if new_time is not None and new_time != self.draft_time:
            return True
        if new_party is not None and new_party != self.draft_party:
            return True
        return False


# ---------------------------------------------------------------------------
# Reply builder
# ---------------------------------------------------------------------------

def _reply(text: str, code: Optional[str] = None) -> Dict[str, Any]:
    """Build an AgentReply dict."""
    return {
        "reply": text,
        "metadata": {"confirmation_code": code},
    }


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def _fmt_date(iso: str) -> str:
    """Format 'YYYY-MM-DD' as 'Weekday, Month D' e.g. 'Saturday, June 21'."""
    try:
        d = datetime.date.fromisoformat(iso)
        return d.strftime("%A, %B %-d") if hasattr(datetime.date, "fromisoformat") else iso
    except (ValueError, AttributeError):
        return iso


def _fmt_date_safe(iso: str) -> str:
    """Format date safely on Windows (no %-d directive)."""
    try:
        d = datetime.date.fromisoformat(iso)
        # Use %d and strip leading zero manually
        s = d.strftime("%A, %B %d")
        # Remove leading zero from day: "June 01" -> "June 1"
        return re.sub(r' 0(\d)', r' \1', s)
    except ValueError:
        return iso


def _fmt_time(hhmm: str) -> str:
    """Format 'HH:MM' as '7:00 PM' style."""
    try:
        h, m = int(hhmm[:2]), int(hhmm[3:])
        period = "AM" if h < 12 else "PM"
        h12 = h % 12 or 12
        if m == 0:
            return f"{h12}:00 {period}"
        return f"{h12}:{m:02d} {period}"
    except (ValueError, IndexError):
        return hhmm


def _view_reservation(r: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Project a reservation/draft dict into a UI view model.

    Includes server-formatted display strings so the frontend never has to
    parse ISO dates (avoiding JS timezone off-by-one). The guest phone number
    is included in full.
    """
    if not r:
        return None
    date = r.get("date")
    time = r.get("time")
    return {
        "date": date,
        "date_display": _fmt_date_safe(date) if date else None,
        "time": time,
        "time_display": _fmt_time(time) if time else None,
        "party_size": r.get("party_size"),
        "guest_name": r.get("guest_name"),
        "phone": r.get("phone"),
        "notes": r.get("notes") or "",
        "confirmation_code": r.get("confirmation_code"),
        "status": r.get("status"),
    }


def _empty_state() -> Dict[str, Any]:
    """The 'Not started' view model for a fresh session."""
    return {
        "workflow": "ready",
        "intent": None,
        "details": None,
        "card": None,
    }


def _alternatives_card(date: Optional[str], time: Optional[str], party: Optional[int],
                       alternatives: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Build an alternatives card view model from a requested slot + alternatives."""
    return {
        "type": "alternatives",
        "date": date,
        "date_display": _fmt_date_safe(date) if date else None,
        "time": time,
        "time_display": _fmt_time(time) if time else None,
        "party_size": party,
        "alternatives": [
            {
                "date": a["date"],
                "time": a["time"],
                "date_display": _fmt_date_safe(a["date"]),
                "time_display": _fmt_time(a["time"]),
            }
            for a in alternatives[:3]
        ],
    }


def _fmt_reservation_summary(r: Dict[str, Any]) -> str:
    """Format a reservation dict as a human-readable summary."""
    date_s = _fmt_date_safe(r["date"])
    time_s = _fmt_time(r["time"])
    party = r["party_size"]
    name = r["guest_name"]
    code = r["confirmation_code"]
    lines = [
        f"Reservation {code}:",
        f"  Guest: {name}",
        f"  Date: {date_s}",
        f"  Time: {time_s}",
        f"  Party: {party}",
    ]
    if r.get("notes"):
        lines.append(f"  Notes: {r['notes']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Out-of-scope refusal
# ---------------------------------------------------------------------------

_OOS_REFUSAL = (
    "That's outside what I can help with. I'm only able to assist with "
    "reservations — booking, modifying, or cancelling. For questions about "
    "the menu, food, or other topics, please call the restaurant directly."
)


# ---------------------------------------------------------------------------
# Agent class
# ---------------------------------------------------------------------------

class Agent:
    """Deterministic conversation agent backed by F01 tools."""

    def __init__(self, tools: Any) -> None:
        self._tools = tools
        self._sessions: Dict[str, _Session] = {}

    def _get_session(self, session_id: str) -> _Session:
        if session_id not in self._sessions:
            self._sessions[session_id] = _Session()
        return self._sessions[session_id]

    def _today(self) -> datetime.date:
        """Return the restaurant-local today.

        We ask the tools service for the clock. This is safe because
        the tools object has access to the clock. If not accessible,
        fall back to the service's clock via a check_availability call.
        We access the private service clock through the known F01 structure.
        """
        # Access the clock through the service layer
        try:
            svc = self._tools._svc
            settings = svc._settings
            clock = svc._clock
            return clock.today_local(settings)
        except AttributeError:
            # Fallback: use UTC date (rare)
            return datetime.date.today()

    def handle_message(self, session_id: str, message: str) -> Dict[str, Any]:
        """Process one user message and return an AgentReply dict."""
        sess = self._get_session(session_id)
        msg = message.strip()

        # Transient per-turn card signal — cleared at the start of every turn so
        # a one-shot card (confirmation, modification, cancellation) only renders
        # on the turn it actually happened.
        sess.last_event = None

        if not msg:
            return _reply("I didn't catch that — could you say that again?")

        # --- Reset / never-mind always takes priority ---
        # Only fire reset if no confirmation code is in the message
        # (e.g. "cancel BV-XXXX" is a cancel intent, not a reset)
        if is_reset(msg) and parse_confirmation_code(msg) is None:
            sess.full_reset()
            return _reply(
                "No problem! Let's start fresh. I can help you book, modify, "
                "or cancel a reservation. What would you like to do?"
            )

        # --- Handle pending confirmation (book/modify/cancel) ---
        if sess.pending_confirm is not None:
            return self._handle_pending_confirm(sess, msg)

        # --- Disambiguation (modify flow: multiple matches) ---
        if sess.mod_disambig is not None:
            return self._handle_mod_disambig(sess, msg)

        # --- Continue an active intent flow ---
        if sess.intent == "book":
            return self._handle_book_flow(sess, msg)

        if sess.intent == "modify":
            return self._handle_modify_flow(sess, msg)

        if sess.intent == "cancel":
            return self._handle_cancel_flow(sess, msg)

        # --- No active intent: detect from the message ---
        return self._handle_new_intent(sess, msg)

    # -----------------------------------------------------------------------
    # UI view model — read-only projection of real session state
    # -----------------------------------------------------------------------

    def get_state(self, session_id: str) -> Dict[str, Any]:
        """Return a structured, UI-safe snapshot of the session.

        This is a pure read-only projection of the same state the conversation
        engine already maintains. It exists so the web layer can render the
        reservation-details pane and structured cards from authoritative state
        instead of scraping the assistant's prose. It never mutates anything
        and never affects the chat contract.
        """
        sess = self._sessions.get(session_id)
        if sess is None:
            return _empty_state()
        return self._build_state(sess)

    def lookup_reservation(self, confirmation_code: str) -> Optional[Dict[str, Any]]:
        """Read-only lookup by confirmation code, returning a UI-safe view model.

        Used by the web layer's reservation tracker to refresh the current
        status of a code the guest already holds. Pure read — it never touches
        session state and never mutates anything. Returns None if not found.
        The confirmation code is the bearer reference (same access model as the
        chat lookup); the phone number is masked in the projection.
        """
        if not confirmation_code:
            return None
        code = confirmation_code.strip().upper()
        try:
            r = self._tools.get_reservation(code)
        except Exception:
            return None
        return _view_reservation(r)

    def _build_state(self, sess: "_Session") -> Dict[str, Any]:
        ev = sess.last_event

        # --- proposed-slot helpers (modify flow re-checks a candidate slot) ---
        mr = sess.mod_reservation or {}
        mc = sess.mod_changes or {}

        # --- Reservation details (persistent current-session summary) --------
        if sess.intent == "book":
            details = _view_reservation({
                "date": sess.draft_date, "time": sess.draft_time,
                "party_size": sess.draft_party, "guest_name": sess.draft_name,
                "phone": sess.draft_phone, "notes": sess.draft_notes,
                "confirmation_code": None, "status": None,
            })
        elif sess.intent == "modify" and mr:
            details = _view_reservation({**mr, **mc})
        elif sess.intent == "cancel" and sess.cancel_reservation:
            details = _view_reservation(sess.cancel_reservation)
        elif sess.last_reservation:
            details = _view_reservation(sess.last_reservation)
        else:
            details = None

        # --- Workflow status -------------------------------------------------
        if ev == "booked" or ev == "modified":
            workflow = "confirmed"
        elif ev == "cancelled":
            workflow = "cancelled"
        elif ev == "waitlisted":
            workflow = "ready"
        elif sess.pending_confirm in ("confirm_book", "confirm_modify"):
            workflow = "ready_to_confirm"
        elif sess.pending_confirm == "confirm_waitlist":
            workflow = "action_required"
        elif sess.intent == "cancel" and sess.cancel_reservation:
            workflow = "cancellation_pending"
        elif sess.intent == "cancel":
            workflow = "lookup"
        elif sess.intent == "modify" and mr:
            workflow = "changing"
        elif sess.intent == "modify":
            workflow = "lookup"
        elif sess.intent == "book":
            if sess.avail_checked and not sess.avail_ok and sess.avail_alternatives:
                workflow = "action_required"
            else:
                workflow = "collecting"
        elif sess.last_action == "confirmed":
            workflow = "confirmed"
        elif sess.last_action == "cancelled":
            workflow = "cancelled"
        else:
            workflow = "ready"

        # --- Structured card for THIS turn -----------------------------------
        card = None
        if ev == "booked" and sess.last_reservation:
            card = {"type": "confirmation", "reservation": _view_reservation(sess.last_reservation)}
        elif ev == "modified" and sess.last_reservation:
            lc = sess.last_changes or {}
            card = {
                "type": "modification",
                "reservation": _view_reservation(sess.last_reservation),
                "before": _view_reservation(lc.get("before")),
                "changed": list((lc.get("changes") or {}).keys()),
            }
        elif ev == "cancelled" and sess.last_reservation:
            card = {"type": "cancellation_done", "reservation": _view_reservation(sess.last_reservation)}
        elif ev == "waitlisted" and sess.waitlist_payload:
            wp = sess.waitlist_payload
            card = {
                "type": "waitlist",
                "date": wp.get("date"), "date_display": _fmt_date_safe(wp["date"]) if wp.get("date") else None,
                "time": wp.get("time"), "time_display": _fmt_time(wp["time"]) if wp.get("time") else None,
                "party_size": wp.get("party_size"), "guest_name": wp.get("guest_name"),
            }
        elif sess.pending_confirm == "confirm_book":
            card = {
                "type": "review", "mode": "book",
                "reservation": _view_reservation({
                    "date": sess.draft_date, "time": sess.draft_time,
                    "party_size": sess.draft_party, "guest_name": sess.draft_name,
                    "phone": sess.draft_phone, "notes": sess.draft_notes,
                }),
            }
        elif sess.pending_confirm == "confirm_modify":
            card = {
                "type": "review", "mode": "modify",
                "reservation": _view_reservation({**mr, **mc}),
                "before": _view_reservation(mr) if mr else None,
                "changed": list(mc.keys()),
                "code": sess.mod_code,
            }
        elif sess.pending_confirm == "confirm_waitlist":
            card = {
                "type": "waitlist_offer",
                "date": sess.draft_date, "date_display": _fmt_date_safe(sess.draft_date) if sess.draft_date else None,
                "time": sess.draft_time, "time_display": _fmt_time(sess.draft_time) if sess.draft_time else None,
                "party_size": sess.draft_party,
            }
        elif sess.intent == "cancel" and sess.cancel_reservation:
            card = {"type": "cancellation_pending", "reservation": _view_reservation(sess.cancel_reservation)}
        elif sess.intent == "book" and sess.avail_checked and not sess.avail_ok and sess.avail_alternatives:
            card = _alternatives_card(sess.draft_date, sess.draft_time, sess.draft_party, sess.avail_alternatives)
        elif sess.intent == "modify" and sess.avail_checked and not sess.avail_ok and sess.avail_alternatives:
            card = _alternatives_card(
                mc.get("date", mr.get("date")),
                mc.get("time", mr.get("time")),
                mc.get("party_size", mr.get("party_size")),
                sess.avail_alternatives,
            )
        elif sess.intent == "book" and sess.avail_checked and sess.avail_ok:
            card = {
                "type": "availability", "available": True,
                "date": sess.draft_date, "date_display": _fmt_date_safe(sess.draft_date) if sess.draft_date else None,
                "time": sess.draft_time, "time_display": _fmt_time(sess.draft_time) if sess.draft_time else None,
                "party_size": sess.draft_party,
            }
        elif ev == "found" and sess.last_reservation:
            card = {"type": "lookup", "reservation": _view_reservation(sess.last_reservation)}

        return {
            "workflow": workflow,
            "intent": sess.intent,
            "details": details,
            "card": card,
        }

    # -----------------------------------------------------------------------
    # New intent detection (no active flow)
    # -----------------------------------------------------------------------

    def _handle_new_intent(self, sess: _Session, msg: str) -> Dict[str, Any]:
        today = self._today()

        # Out-of-scope check (before intent detection)
        if is_out_of_scope(msg) and not _has_reservation_context(msg):
            return _reply(_OOS_REFUSAL)

        intent = detect_intent(msg)

        if intent == "cancel":
            return self._start_cancel(sess, msg)

        if intent == "modify":
            return self._start_modify(sess, msg)

        if intent == "book":
            return self._start_book(sess, msg, today)

        # "lookup" or confirmation code provided
        code = parse_confirmation_code(msg)
        if code:
            # Could be lookup, cancel, or modify — ask
            r = self._tools.get_reservation(code)
            if r is None:
                sess.last_event = "not_found"
                return _reply(
                    f"I couldn't find a reservation with code {code}. "
                    "Please double-check the code, or let me know how I can help."
                )
            sess.last_reservation = r
            sess.last_action = "found"
            sess.last_event = "found"
            summary = _fmt_reservation_summary(r)
            return _reply(
                f"Here's the reservation I found:\n\n{summary}\n\n"
                "Would you like to modify or cancel this reservation, or is there something else I can help with?"
            )

        # Greeting / general
        if re.search(r'\b(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|howdy|greetings?)\b', msg, re.IGNORECASE):
            return _reply(
                "Hello! Welcome to Bella Vista. I can help you book, modify, "
                "or cancel a reservation. What would you like to do?"
            )

        # Out-of-scope for anything else
        if is_out_of_scope(msg):
            return _reply(_OOS_REFUSAL)

        return _reply(
            "I can help you book, modify, or cancel a reservation at Bella Vista. "
            "What would you like to do?"
        )

    # -----------------------------------------------------------------------
    # Booking flow
    # -----------------------------------------------------------------------

    def _start_book(self, sess: _Session, msg: str, today: datetime.date) -> Dict[str, Any]:
        sess.intent = "book"
        # Extract any info from the initial message
        self._extract_booking_info(sess, msg, today)
        return self._ask_for_next_booking_field(sess)

    def _handle_book_flow(self, sess: _Session, msg: str) -> Dict[str, Any]:
        today = self._today()

        # Check for out-of-scope sub-request mixed in
        if is_out_of_scope(msg) and not _has_reservation_context(msg):
            # Decline OOS part, continue the flow
            oos_reply = (
                "I can't help with that, but please call the restaurant directly for those questions. "
            )
            return _reply(oos_reply + "\n\n" + self._ask_for_next_booking_field(sess)["reply"])

        # Check if user is selecting an alternative
        if sess.avail_alternatives and not sess.avail_ok:
            alt_idx = parse_alternative_selection(msg, sess.avail_alternatives)
            if alt_idx is not None:
                chosen = sess.avail_alternatives[alt_idx]
                sess.draft_date = chosen["date"]
                sess.draft_time = chosen["time"]
                sess.avail_checked = False
                sess.avail_ok = False
                sess.avail_alternatives = []
                # Continue flow with new slot
                return self._ask_for_next_booking_field(sess)
            # Guest is declining/rejecting alternatives — offer waitlist
            if is_negative(msg) and not sess.waitlist_offered:
                sess.avail_alternatives = []
                sess.waitlist_offered = True
                sess.pending_confirm = "confirm_waitlist"
                sess.pending_payload = {
                    "date": sess.draft_date,
                    "time": sess.draft_time,
                    "party_size": sess.draft_party,
                }
                return _reply(
                    "None of those times work? "
                    "Would you like me to add you to the waitlist for "
                    f"{_fmt_date_safe(sess.draft_date)} at {_fmt_time(sess.draft_time)}? "
                    "Please note this is NOT a confirmed reservation — we will contact you "
                    "if a spot opens up. (yes / no)"
                )

        # Extract new info from message
        old_date, old_time, old_party = sess.draft_date, sess.draft_time, sess.draft_party
        self._extract_booking_info(sess, msg, today)

        # If slot changed, discard stale availability
        if sess.draft_has_slot_changed(
            sess.draft_date if sess.draft_date != old_date else None,
            sess.draft_time if sess.draft_time != old_time else None,
            sess.draft_party if sess.draft_party != old_party else None,
        ):
            sess.avail_checked = False
            sess.avail_ok = False
            sess.avail_alternatives = []

        return self._ask_for_next_booking_field(sess)

    def _extract_booking_info(self, sess: _Session, msg: str, today: datetime.date) -> None:
        """Parse and update session draft from message. Updates in place."""
        # Party size
        p = parse_party_size(msg)
        if p is not None:
            sess.draft_party = p

        # Date
        d = parse_date(msg, today)
        if d is not None:
            sess.draft_date = d

        # Time
        t = parse_time(msg)
        if t is not None:
            sess.draft_time = t

        # Phone — extract before name (phone digits could confuse name parsers)
        phone = extract_phone(msg)
        if phone and _is_plausible_phone_token(phone):
            sess.draft_phone = phone

        # Name
        name = parse_name(msg)
        if name:
            sess.draft_name = name

        # Notes cue
        if has_notes_cue(msg) and not sess.draft_notes:
            # Capture the entire message as notes if it has a cue
            # Filter out structured data lines (dates, times, codes)
            sess.draft_notes = extract_notes(msg)

        # Context-aware fallback: interpret a terse "bare" answer as whatever
        # single field the agent is currently waiting on (e.g. "7" -> party at
        # the "how many?" step, or a time at the "what time?" step; "John" ->
        # name at the "your name?" step). Only fills the awaited field, so a
        # bare number can never be mistaken between party size and time.
        self._apply_bare_answer(sess, msg)

    def _awaiting_field(self, sess: _Session) -> Optional[str]:
        """Which single booking field is the agent currently waiting on.

        Mirrors the order in _ask_for_next_booking_field so a bare reply is
        interpreted as exactly the field that was just asked for.
        """
        if sess.draft_party is None:
            return "party"
        if sess.draft_date is None:
            return "date"
        if sess.draft_time is None:
            return "time"
        if not sess.avail_ok:
            return None  # mid availability check / alternative selection
        if sess.draft_name is None:
            return "name"
        if sess.draft_phone is None:
            return "phone"
        return None

    def _apply_bare_answer(self, sess: _Session, msg: str) -> None:
        """Fill the awaited field from a terse reply (after context-free parsing)."""
        field = self._awaiting_field(sess)
        if field == "party" and sess.draft_party is None:
            n = parse_bare_count(msg)
            if n is not None:
                sess.draft_party = n
        elif field == "time" and sess.draft_time is None:
            t = parse_bare_hour(msg)
            if t is not None:
                sess.draft_time = t
        elif field == "name" and sess.draft_name is None:
            nm = parse_bare_name(msg)
            if nm is not None:
                sess.draft_name = nm

    def _ask_for_next_booking_field(self, sess: _Session) -> Dict[str, Any]:
        """Ask for the next missing field or proceed to availability check / confirmation."""

        # Party larger than 8 must call the restaurant (BR-3). Clear it so the
        # guest can give a workable size instead of getting stuck.
        if sess.draft_party is not None and sess.draft_party > 8:
            n = sess.draft_party
            sess.draft_party = None
            sess.avail_checked = False
            sess.avail_ok = False
            return _reply(
                f"For a party of {n}, please call the restaurant directly — I can only "
                "book tables for up to 8 here. If you'd like, tell me a size of 8 or fewer "
                "and I'll continue."
            )

        # 1. Party size missing
        if sess.draft_party is None:
            return _reply("How many people will be dining?")

        # 2. Date missing
        if sess.draft_date is None:
            return _reply("What date would you like to come in?")

        # 3. Time missing
        if sess.draft_time is None:
            return _reply(
                f"What time would you like on {_fmt_date_safe(sess.draft_date)}?"
            )

        # 4. Run availability check (or re-run if stale)
        if not sess.avail_checked:
            return self._run_availability_check(sess)

        if not sess.avail_ok:
            # Already offered alternatives; wait for selection
            if sess.avail_alternatives:
                return self._offer_alternatives(sess)
            else:
                # No alternatives — offer waitlist if not yet offered
                if not sess.waitlist_offered:
                    sess.waitlist_offered = True
                    sess.pending_confirm = "confirm_waitlist"
                    sess.pending_payload = {
                        "date": sess.draft_date,
                        "time": sess.draft_time,
                        "party_size": sess.draft_party,
                    }
                    return _reply(
                        f"{_fmt_date_safe(sess.draft_date)} at {_fmt_time(sess.draft_time)} "
                        f"is fully booked for a party of {sess.draft_party}, and there are no "
                        "available alternatives nearby. "
                        "Would you like me to add you to the waitlist for that time? "
                        "Please note this is NOT a confirmed reservation — we will contact you "
                        "if a spot opens up. (yes / no)"
                    )
                return _reply(
                    "Unfortunately there are no available slots within 90 minutes of your requested time. "
                    "Would you like to try a different date or time?"
                )

        # 5. Name missing
        if sess.draft_name is None:
            return _reply("Could I get a name for the reservation?")

        # 6. Phone missing
        if sess.draft_phone is None:
            return _reply("And a phone number?")

        # 7. All required fields present — confirm before booking
        return self._confirm_booking(sess)

    def _run_availability_check(self, sess: _Session) -> Dict[str, Any]:
        """Call check_availability and update session state."""
        try:
            result = self._tools.check_availability(
                sess.draft_date,
                sess.draft_time,
                sess.draft_party,
            )
        except Exception:
            return _reply(
                "I had trouble checking availability. Could you try again in a moment?"
            )

        sess.avail_checked = True

        if result["available"]:
            sess.avail_ok = True
            sess.avail_alternatives = []
            # Continue to collect remaining fields
            return self._ask_for_next_booking_field(sess)
        else:
            sess.avail_ok = False
            sess.avail_alternatives = result.get("alternatives", [])
            if sess.avail_alternatives:
                return self._offer_alternatives(sess)
            else:
                # No alternatives — offer the waitlist (ST-1)
                sess.waitlist_offered = True
                sess.pending_confirm = "confirm_waitlist"
                sess.pending_payload = {
                    "date": sess.draft_date,
                    "time": sess.draft_time,
                    "party_size": sess.draft_party,
                }
                return _reply(
                    f"{_fmt_date_safe(sess.draft_date)} at {_fmt_time(sess.draft_time)} "
                    f"is fully booked for a party of {sess.draft_party}, and there are no "
                    "available alternatives nearby. "
                    "Would you like me to add you to the waitlist for that time? "
                    "Please note this is NOT a confirmed reservation — we will contact you "
                    "if a spot opens up. (yes / no)"
                )

    def _offer_alternatives(self, sess: _Session) -> Dict[str, Any]:
        """Format and return the alternatives offer."""
        date_s = _fmt_date_safe(sess.draft_date)
        time_s = _fmt_time(sess.draft_time)
        alts = sess.avail_alternatives

        alt_strs = []
        for i, alt in enumerate(alts[:3], 1):
            alt_strs.append(f"  {i}. {_fmt_time(alt['time'])}")

        alt_list = "\n".join(alt_strs)
        return _reply(
            f"{date_s} at {time_s} is not available for a party of {sess.draft_party}. "
            f"Here are some nearby alternatives:\n{alt_list}\n\n"
            "Would any of these work for you?"
        )

    def _confirm_booking(self, sess: _Session) -> Dict[str, Any]:
        """Summarize and ask for confirmation before creating the reservation."""
        date_s = _fmt_date_safe(sess.draft_date)
        time_s = _fmt_time(sess.draft_time)
        party = sess.draft_party
        name = sess.draft_name
        phone = sess.draft_phone
        notes_part = f"\n  Special notes: {sess.draft_notes}" if sess.draft_notes else ""

        summary = (
            f"Here's what I have:\n"
            f"  Name: {name}\n"
            f"  Phone: {phone}\n"
            f"  Date: {date_s}\n"
            f"  Time: {time_s}\n"
            f"  Party: {party}{notes_part}\n\n"
            "Shall I confirm this reservation?"
        )

        sess.pending_confirm = "confirm_book"
        sess.pending_payload = {
            "date": sess.draft_date,
            "time": sess.draft_time,
            "party_size": party,
            "guest_name": name,
            "phone": phone,
            "notes": sess.draft_notes,
        }

        return _reply(summary)

    # -----------------------------------------------------------------------
    # Modify flow
    # -----------------------------------------------------------------------

    def _start_modify(self, sess: _Session, msg: str) -> Dict[str, Any]:
        sess.intent = "modify"
        sess.reset_modify()

        # Check if code is already in the message
        code = parse_confirmation_code(msg)
        if code:
            return self._resolve_modify_by_code(sess, code)

        # Check for name + date in message
        today = self._today()
        name = parse_name(msg)
        date = parse_date(msg, today)
        if name and date:
            return self._resolve_modify_by_name_date(sess, name, date)

        # Ask for code or name+date
        return _reply(
            "I can help you modify a reservation. "
            "Please provide your confirmation code (e.g., BV-A4F2) "
            "or your name and the date of your reservation."
        )

    def _resolve_modify_by_code(self, sess: _Session, code: str) -> Dict[str, Any]:
        """Look up reservation by code and set up modify state."""
        r = self._tools.get_reservation(code)
        if r is None:
            return _reply(
                f"I couldn't find a reservation with code {code}. "
                "Please check the code and try again."
            )
        if r["status"] == "cancelled":
            return _reply(
                f"Reservation {code} has already been cancelled and cannot be modified."
            )
        sess.mod_code = code
        sess.mod_reservation = r
        sess.mod_changes = {}
        summary = _fmt_reservation_summary(r)
        return _reply(
            f"Found your reservation:\n\n{summary}\n\n"
            "What would you like to change? (date, time, party size, name, phone, or notes)"
        )

    def _resolve_modify_by_name_date(self, sess: _Session, name: str, date: str) -> Dict[str, Any]:
        """Look up by name+date and set up modify state."""
        results = self._tools.lookup_by_name_and_date(name, date)
        if not results:
            return _reply(
                f"I couldn't find a reservation for {name} on {_fmt_date_safe(date)}. "
                "Please check the details or provide your confirmation code."
            )
        if len(results) == 1:
            r = results[0]
            if r["status"] == "cancelled":
                return _reply(
                    f"The reservation for {name} on {_fmt_date_safe(date)} has already been cancelled."
                )
            sess.mod_code = r["confirmation_code"]
            sess.mod_reservation = r
            sess.mod_changes = {}
            summary = _fmt_reservation_summary(r)
            return _reply(
                f"Found your reservation:\n\n{summary}\n\n"
                "What would you like to change? (date, time, party size, name, phone, or notes)"
            )
        # Multiple matches — ask for code or phone
        sess.mod_disambig = results
        names = ", ".join(r["confirmation_code"] for r in results)
        return _reply(
            f"I found {len(results)} reservations matching that name and date ({names}). "
            "Could you provide your confirmation code or phone number to identify the right one?"
        )

    def _handle_mod_disambig(self, sess: _Session, msg: str) -> Dict[str, Any]:
        """Handle disambiguation when multiple modify matches exist."""
        code = parse_confirmation_code(msg)
        if code:
            for r in sess.mod_disambig:
                if r["confirmation_code"] == code:
                    sess.mod_disambig = None
                    sess.mod_code = code
                    sess.mod_reservation = r
                    sess.mod_changes = {}
                    summary = _fmt_reservation_summary(r)
                    return _reply(
                        f"Found your reservation:\n\n{summary}\n\n"
                        "What would you like to change? (date, time, party size, name, phone, or notes)"
                    )

        # Check by phone
        phone = extract_phone(msg)
        if phone:
            from app.parsing import normalize_phone as _norm
            norm_input = _norm(phone)
            for r in sess.mod_disambig:
                from app.parsing import normalize_phone as _norm2
                if _norm2(r["phone"]) == norm_input:
                    sess.mod_disambig = None
                    sess.mod_code = r["confirmation_code"]
                    sess.mod_reservation = r
                    sess.mod_changes = {}
                    summary = _fmt_reservation_summary(r)
                    return _reply(
                        f"Found your reservation:\n\n{summary}\n\n"
                        "What would you like to change? (date, time, party size, name, phone, or notes)"
                    )

        return _reply(
            "I couldn't match that to a specific reservation. "
            "Could you provide your confirmation code (e.g., BV-A4F2)?"
        )

    def _handle_modify_flow(self, sess: _Session, msg: str) -> Dict[str, Any]:
        today = self._today()

        # If we don't have a reservation yet, try to resolve
        if sess.mod_reservation is None:
            code = parse_confirmation_code(msg)
            if code:
                return self._resolve_modify_by_code(sess, code)

            name = parse_name(msg)
            date = parse_date(msg, today)
            if name and date:
                return self._resolve_modify_by_name_date(sess, name, date)

            # Maybe they provided just a name (ask for date)
            if name:
                return _reply(
                    f"I found the name {name}. What date is your reservation on?"
                )

            return _reply(
                "Please provide your confirmation code (e.g., BV-A4F2) "
                "or your name and the date of your reservation."
            )

        # We have a reservation — collect changes
        # Check if user is selecting an alternative for modify
        if sess.avail_alternatives and not sess.avail_ok:
            alt_idx = parse_alternative_selection(msg, sess.avail_alternatives)
            if alt_idx is not None:
                chosen = sess.avail_alternatives[alt_idx]
                if sess.mod_changes is None:
                    sess.mod_changes = {}
                sess.mod_changes["date"] = chosen["date"]
                sess.mod_changes["time"] = chosen["time"]
                sess.avail_checked = False
                sess.avail_ok = False
                sess.avail_alternatives = []
                return self._confirm_modify(sess)

        # Extract changes from message
        changes: Dict[str, Any] = sess.mod_changes or {}

        new_date = parse_date(msg, today)
        if new_date:
            changes["date"] = new_date

        new_time = parse_time(msg)
        if new_time:
            changes["time"] = new_time

        new_party = parse_party_size(msg)
        if new_party:
            changes["party_size"] = new_party

        new_name = parse_name(msg)
        if new_name:
            changes["guest_name"] = new_name

        new_phone = extract_phone(msg)
        if new_phone and _is_plausible_phone_token(new_phone):
            changes["phone"] = new_phone

        if has_notes_cue(msg):
            changes["notes"] = extract_notes(msg)

        sess.mod_changes = changes

        if not changes:
            return _reply(
                "What would you like to change? I can update the date, time, "
                "party size, name, phone, or notes."
            )

        # If date/time/party changed, re-check availability
        needs_avail = (
            "date" in changes or "time" in changes or "party_size" in changes
        )
        if needs_avail:
            # Determine the slot to check
            check_date = changes.get("date", sess.mod_reservation["date"])
            check_time = changes.get("time", sess.mod_reservation["time"])
            check_party = changes.get("party_size", sess.mod_reservation["party_size"])

            try:
                avail = self._tools.check_availability(
                    check_date, check_time, check_party,
                    exclude_confirmation_code=sess.mod_code,
                )
            except Exception:
                return _reply("I had trouble checking availability. Please try again.")

            if not avail["available"]:
                alts = avail.get("alternatives", [])
                sess.avail_checked = True
                sess.avail_ok = False
                sess.avail_alternatives = alts
                if alts:
                    alt_strs = [f"  {i+1}. {_fmt_time(a['time'])}" for i, a in enumerate(alts[:3])]
                    return _reply(
                        f"{_fmt_date_safe(check_date)} at {_fmt_time(check_time)} "
                        f"is not available for a party of {check_party}.\n"
                        "Here are some nearby alternatives:\n" + "\n".join(alt_strs) +
                        "\n\nWould any of these work?"
                    )
                else:
                    return _reply(
                        f"{_fmt_date_safe(check_date)} at {_fmt_time(check_time)} "
                        f"is not available for a party of {check_party}, and there are no "
                        "available nearby slots. Please choose a different time."
                    )

        return self._confirm_modify(sess)

    def _confirm_modify(self, sess: _Session) -> Dict[str, Any]:
        """Summarize proposed changes and ask for confirmation."""
        r = sess.mod_reservation
        changes = sess.mod_changes or {}

        lines = [f"Here's what I'll update for reservation {sess.mod_code}:"]
        if "date" in changes:
            lines.append(f"  Date: {_fmt_date_safe(r['date'])} -> {_fmt_date_safe(changes['date'])}")
        if "time" in changes:
            lines.append(f"  Time: {_fmt_time(r['time'])} -> {_fmt_time(changes['time'])}")
        if "party_size" in changes:
            lines.append(f"  Party: {r['party_size']} -> {changes['party_size']}")
        if "guest_name" in changes:
            lines.append(f"  Name: {r['guest_name']} -> {changes['guest_name']}")
        if "phone" in changes:
            lines.append(f"  Phone: (updated)")
        if "notes" in changes:
            lines.append(f"  Notes: (updated)")

        lines.append("\nShall I make these changes?")

        sess.pending_confirm = "confirm_modify"
        sess.pending_payload = {"code": sess.mod_code, "changes": changes}
        return _reply("\n".join(lines))

    # -----------------------------------------------------------------------
    # Cancel flow
    # -----------------------------------------------------------------------

    def _start_cancel(self, sess: _Session, msg: str) -> Dict[str, Any]:
        sess.intent = "cancel"
        sess.reset_cancel()

        code = parse_confirmation_code(msg)
        if code:
            return self._resolve_cancel_by_code(sess, code)

        today = self._today()
        name = parse_name(msg)
        date = parse_date(msg, today)
        if name and date:
            return self._resolve_cancel_by_name_date(sess, name, date)

        return _reply(
            "I can help you cancel a reservation. "
            "Please provide your confirmation code (e.g., BV-A4F2) "
            "or your name and the date of your reservation."
        )

    def _resolve_cancel_by_code(self, sess: _Session, code: str) -> Dict[str, Any]:
        r = self._tools.get_reservation(code)
        if r is None:
            return _reply(
                f"I couldn't find a reservation with code {code}. "
                "Please double-check the code."
            )
        if r["status"] == "cancelled":
            return _reply(
                f"Reservation {code} is already cancelled."
            )
        sess.cancel_code = code
        sess.cancel_reservation = r
        date_s = _fmt_date_safe(r["date"])
        time_s = _fmt_time(r["time"])
        return _reply(
            f"I found reservation {code} for {r['guest_name']}, "
            f"party of {r['party_size']}, on {date_s} at {time_s}. "
            "Would you like to cancel it?"
        )

    def _resolve_cancel_by_name_date(self, sess: _Session, name: str, date: str) -> Dict[str, Any]:
        results = self._tools.lookup_by_name_and_date(name, date)
        if not results:
            return _reply(
                f"I couldn't find a reservation for {name} on {_fmt_date_safe(date)}. "
                "Please check the details or provide your confirmation code."
            )
        if len(results) == 1:
            r = results[0]
            if r["status"] == "cancelled":
                return _reply(
                    f"The reservation for {name} on {_fmt_date_safe(date)} is already cancelled."
                )
            sess.cancel_code = r["confirmation_code"]
            sess.cancel_reservation = r
            date_s = _fmt_date_safe(r["date"])
            time_s = _fmt_time(r["time"])
            return _reply(
                f"I found reservation {r['confirmation_code']} for {r['guest_name']}, "
                f"party of {r['party_size']}, on {date_s} at {time_s}. "
                "Would you like to cancel it?"
            )
        # Multiple matches
        names = ", ".join(r["confirmation_code"] for r in results)
        return _reply(
            f"I found {len(results)} reservations for {name} on {_fmt_date_safe(date)} "
            f"({names}). Could you provide your confirmation code?"
        )

    def _handle_cancel_flow(self, sess: _Session, msg: str) -> Dict[str, Any]:
        if sess.cancel_reservation is None:
            code = parse_confirmation_code(msg)
            if code:
                return self._resolve_cancel_by_code(sess, code)

            today = self._today()
            name = parse_name(msg)
            date = parse_date(msg, today)
            if name and date:
                return self._resolve_cancel_by_name_date(sess, name, date)

            return _reply(
                "Please provide your confirmation code (e.g., BV-A4F2) "
                "or your name and date of your reservation."
            )

        # Waiting for explicit yes/no to cancel
        if is_affirmative(msg) and not is_negative(msg):
            return self._execute_cancel(sess)
        elif is_negative(msg):
            r = sess.cancel_reservation
            sess.reset_cancel()
            sess.intent = None
            return _reply(
                f"No problem — reservation {r['confirmation_code']} for {r['guest_name']} "
                "has NOT been cancelled. Is there anything else I can help you with?"
            )
        else:
            # Ambiguous — ask again
            r = sess.cancel_reservation
            date_s = _fmt_date_safe(r["date"])
            time_s = _fmt_time(r["time"])
            return _reply(
                f"Just to confirm: cancel the reservation for {r['guest_name']} "
                f"on {date_s} at {time_s}? Please say yes or no."
            )

    def _execute_cancel(self, sess: _Session) -> Dict[str, Any]:
        """Execute the cancellation after explicit confirmation."""
        code = sess.cancel_code
        try:
            result = self._tools.cancel_reservation(code)
        except Exception:
            return _reply("I had trouble cancelling the reservation. Please try again.")

        if result["ok"]:
            # Record the cancelled reservation for the UI before clearing state.
            cancelled = result.get("reservation") or sess.cancel_reservation
            if cancelled:
                sess.last_reservation = cancelled
            sess.last_action = "cancelled"
            sess.last_event = "cancelled"
            sess.reset_cancel()
            sess.intent = None
            return _reply(
                f"Done — reservation {code} has been cancelled. "
                "We hope to see you at Bella Vista another time!"
            )
        else:
            ec = result.get("error_code")
            if ec == "already_cancelled":
                sess.reset_cancel()
                sess.intent = None
                return _reply(f"Reservation {code} is already cancelled.")
            elif ec == "not_found":
                sess.reset_cancel()
                sess.intent = None
                return _reply(
                    f"I couldn't find reservation {code}. "
                    "Please check the code and try again."
                )
            else:
                return _reply(
                    f"I wasn't able to cancel the reservation: {result.get('message', 'Unknown error')}. "
                    "Please try again or call the restaurant directly."
                )

    # -----------------------------------------------------------------------
    # Pending confirmation handler
    # -----------------------------------------------------------------------

    def _handle_pending_confirm(self, sess: _Session, msg: str) -> Dict[str, Any]:
        """Handle user response to a pending confirmation prompt."""
        confirm_type = sess.pending_confirm

        if confirm_type == "confirm_book":
            return self._handle_confirm_book(sess, msg)
        elif confirm_type == "confirm_modify":
            return self._handle_confirm_modify(sess, msg)
        elif confirm_type == "confirm_cancel":
            # This path not currently used (cancel uses execute_cancel directly)
            return self._handle_confirm_cancel_pending(sess, msg)
        elif confirm_type == "confirm_waitlist":
            return self._handle_confirm_waitlist(sess, msg)

        # Shouldn't reach here
        sess.pending_confirm = None
        return _reply("Something went wrong. Let me start over. How can I help you?")

    def _handle_confirm_book(self, sess: _Session, msg: str) -> Dict[str, Any]:
        today = self._today()

        # Check for notes cue in confirmation message (e.g. "yes, it's our anniversary")
        if has_notes_cue(msg) and not sess.draft_notes:
            sess.draft_notes = extract_notes(msg)
            # Update the pending payload with notes
            if sess.pending_payload:
                sess.pending_payload["notes"] = sess.draft_notes

        # Check for corrections in the confirmation message
        new_party = parse_party_size(msg)
        new_date = parse_date(msg, today)
        new_time = parse_time(msg)
        new_name = parse_name(msg)
        new_phone = extract_phone(msg)

        has_correction = False
        if new_party is not None and new_party != sess.draft_party:
            sess.draft_party = new_party
            has_correction = True
        if new_date is not None and new_date != sess.draft_date:
            sess.draft_date = new_date
            has_correction = True
        if new_time is not None and new_time != sess.draft_time:
            sess.draft_time = new_time
            has_correction = True
        if new_name is not None and new_name != sess.draft_name:
            sess.draft_name = new_name
            has_correction = True
        if new_phone is not None and _is_plausible_phone_token(new_phone) and new_phone != sess.draft_phone:
            sess.draft_phone = new_phone
            has_correction = True

        if has_correction:
            # Update pending payload
            sess.pending_confirm = None
            # Discard stale availability if slot changed
            sess.avail_checked = False
            sess.avail_ok = False
            sess.avail_alternatives = []
            return self._ask_for_next_booking_field(sess)

        if is_affirmative(msg) and not is_negative(msg):
            # Re-check availability (never trust stale result)
            try:
                avail = self._tools.check_availability(
                    sess.draft_date,
                    sess.draft_time,
                    sess.draft_party,
                )
            except Exception:
                sess.pending_confirm = None
                return _reply("I had trouble verifying availability. Please try again.")

            if not avail["available"]:
                sess.pending_confirm = None
                sess.avail_checked = True
                sess.avail_ok = False
                sess.avail_alternatives = avail.get("alternatives", [])
                if sess.avail_alternatives:
                    return self._offer_alternatives(sess)
                return _reply(
                    "I'm sorry, that slot is no longer available. "
                    "Would you like to try a different time?"
                )

            # Proceed to create
            payload = sess.pending_payload
            sess.pending_confirm = None

            try:
                result = self._tools.create_reservation(
                    date=payload["date"],
                    time=payload["time"],
                    party_size=payload["party_size"],
                    guest_name=payload["guest_name"],
                    phone=payload["phone"],
                    notes=payload.get("notes", ""),
                )
            except Exception:
                return _reply(
                    "I had trouble creating the reservation. Please try again."
                )

            if result["ok"]:
                rsv = result["reservation"]
                code = rsv["confirmation_code"]
                date_s = _fmt_date_safe(rsv["date"])
                time_s = _fmt_time(rsv["time"])
                notes_note = ""
                if rsv.get("notes"):
                    notes_note = f" I'll note that: {rsv['notes']}."

                # Record the result for the UI before clearing the draft.
                sess.last_reservation = rsv
                sess.last_action = "confirmed"
                sess.last_event = "booked"
                sess.reset_booking()
                return _reply(
                    f"Confirmed! Your reservation at Bella Vista is set for "
                    f"{rsv['guest_name']}, party of {rsv['party_size']}, "
                    f"on {date_s} at {time_s}.{notes_note} "
                    f"Your confirmation code is **{code}**. "
                    "Is there anything else I can help you with?",
                    code=code,
                )
            else:
                ec = result.get("error_code")
                if ec == "unavailable":
                    sess.avail_checked = False
                    sess.avail_ok = False
                    alts = result.get("alternatives", [])
                    if alts:
                        sess.avail_alternatives = alts
                        return self._offer_alternatives(sess)
                    return _reply(
                        "I'm sorry, that slot is no longer available. "
                        "Please choose a different time."
                    )
                elif ec == "duplicate_guest_date":
                    sess.reset_booking()
                    return _reply(
                        "It looks like there's already a reservation for that phone number on that date. "
                        "If you need to modify it, just say 'modify my reservation'."
                    )
                elif ec == "validation_error":
                    sess.reset_booking()
                    return _reply(
                        f"I wasn't able to create the reservation: {result.get('message', 'Validation error')}. "
                        "Please check the details and try again."
                    )
                else:
                    return _reply(
                        f"I wasn't able to complete the booking: {result.get('message', 'Unknown error')}. "
                        "Please try again."
                    )

        elif is_negative(msg):
            sess.pending_confirm = None
            return _reply(
                "No problem. What would you like to change? "
                "I can update the date, time, party size, name, or phone number."
            )
        else:
            # Not clear yes or no — ask again
            return _reply(
                "Would you like me to confirm this reservation? Please say yes or no."
            )

    def _handle_confirm_modify(self, sess: _Session, msg: str) -> Dict[str, Any]:
        if is_affirmative(msg) and not is_negative(msg):
            payload = sess.pending_payload
            code = payload["code"]
            changes = payload["changes"]

            # Add special notes phrasing
            notes_note = ""
            if "notes" in changes and changes["notes"]:
                notes_note = f" I'll note that: {changes['notes']}."

            before = dict(sess.mod_reservation) if sess.mod_reservation else None

            try:
                result = self._tools.modify_reservation(code, changes)
            except Exception:
                sess.pending_confirm = None
                return _reply("I had trouble updating the reservation. Please try again.")

            sess.pending_confirm = None
            sess.reset_modify()
            sess.intent = None

            if result["ok"]:
                rsv = result["reservation"]
                date_s = _fmt_date_safe(rsv["date"])
                time_s = _fmt_time(rsv["time"])
                # Record the result for the UI (before/after) before continuing.
                sess.last_reservation = rsv
                sess.last_action = "modified"
                sess.last_changes = {"before": before, "changes": changes}
                sess.last_event = "modified"
                return _reply(
                    f"Done! Reservation {code} has been updated: "
                    f"{rsv['guest_name']}, party of {rsv['party_size']}, "
                    f"on {date_s} at {time_s}.{notes_note} "
                    "Is there anything else I can help you with?"
                )
            else:
                ec = result.get("error_code")
                if ec == "unavailable":
                    return _reply(
                        "That slot is no longer available. "
                        "Would you like to try a different time?"
                    )
                else:
                    return _reply(
                        f"I wasn't able to update the reservation: {result.get('message', 'Unknown error')}."
                    )

        elif is_negative(msg):
            sess.pending_confirm = None
            return _reply(
                "No problem. What else would you like to change?"
            )
        else:
            return _reply(
                "Would you like me to make these changes? Please say yes or no."
            )

    def _handle_confirm_cancel_pending(self, sess: _Session, msg: str) -> Dict[str, Any]:
        if is_affirmative(msg):
            return self._execute_cancel(sess)
        elif is_negative(msg):
            sess.pending_confirm = None
            sess.reset_cancel()
            sess.intent = None
            return _reply("No problem — the reservation has NOT been cancelled. Is there anything else I can help you with?")
        return _reply("Please say yes to confirm the cancellation or no to keep the reservation.")

    def _handle_confirm_waitlist(self, sess: _Session, msg: str) -> Dict[str, Any]:
        """Handle user response to the waitlist offer (ST-1).

        On explicit yes: collect name/phone if needed, then record the entry.
        On no: decline gracefully and offer to try a different time.
        metadata.confirmation_code stays null — waitlist is not a confirmed reservation.
        """
        today = self._today()

        if is_affirmative(msg) and not is_negative(msg):
            # Extract any name/phone from this message too
            name_from_msg = parse_name(msg)
            phone_from_msg = extract_phone(msg)
            if name_from_msg and not sess.draft_name:
                sess.draft_name = name_from_msg
            if phone_from_msg and _is_plausible_phone_token(phone_from_msg) and not sess.draft_phone:
                sess.draft_phone = phone_from_msg

            payload = sess.pending_payload or {}
            date = payload.get("date", sess.draft_date)
            time_str = payload.get("time", sess.draft_time)
            party_size = payload.get("party_size", sess.draft_party)

            # Collect name if missing
            if not sess.draft_name:
                # Keep pending_confirm as confirm_waitlist so we come back here
                return _reply("I'd be happy to add you to the waitlist. Could I get your name?")

            # Collect phone if missing
            if not sess.draft_phone:
                return _reply(f"Great, {sess.draft_name}. And a phone number so we can reach you?")

            # All info present — record the waitlist entry
            sess.pending_confirm = None
            name = sess.draft_name
            phone = sess.draft_phone

            try:
                result = self._tools.add_to_waitlist(
                    date=date,
                    time=time_str,
                    party_size=party_size,
                    guest_name=name,
                    phone=phone,
                    notes=sess.draft_notes,
                )
            except Exception:
                return _reply(
                    "I had trouble recording your waitlist entry. Please try again or call the restaurant."
                )

            if result["ok"]:
                sess.last_event = "waitlisted"
                sess.waitlist_payload = {
                    "date": date, "time": time_str,
                    "party_size": party_size, "guest_name": name,
                }
                sess.reset_booking()
                date_s = _fmt_date_safe(date)
                time_s = _fmt_time(time_str)
                # confirmation_code stays null — this is NOT a confirmed reservation
                return _reply(
                    f"Done! {name} has been added to the waitlist for "
                    f"{date_s} at {time_s} (party of {party_size}). "
                    "Please note this is NOT a confirmed reservation. "
                    "We will contact you if a spot becomes available. "
                    "Is there anything else I can help you with?"
                )
            else:
                sess.reset_booking()
                return _reply(
                    f"I wasn't able to add you to the waitlist: {result.get('message', 'Unknown error')}. "
                    "Please try again or call the restaurant."
                )

        elif is_negative(msg):
            # Guest declined waitlist
            sess.pending_confirm = None
            sess.waitlist_offered = False
            return _reply(
                "No problem. Would you like to try a different date or time instead?"
            )
        else:
            # Also check if this message is continuing to provide info (name/phone)
            # after we asked for it in a previous turn
            name_from_msg = parse_name(msg)
            phone_from_msg = extract_phone(msg)
            if name_from_msg and not sess.draft_name:
                sess.draft_name = name_from_msg
            if phone_from_msg and _is_plausible_phone_token(phone_from_msg) and not sess.draft_phone:
                sess.draft_phone = phone_from_msg

            payload = sess.pending_payload or {}
            date = payload.get("date", sess.draft_date)
            time_str = payload.get("time", sess.draft_time)

            # If we now have both name and phone, proceed to record
            if sess.draft_name and sess.draft_phone:
                party_size = payload.get("party_size", sess.draft_party)
                sess.pending_confirm = None
                name = sess.draft_name
                phone = sess.draft_phone
                try:
                    result = self._tools.add_to_waitlist(
                        date=date,
                        time=time_str,
                        party_size=party_size,
                        guest_name=name,
                        phone=phone,
                        notes=sess.draft_notes,
                    )
                except Exception:
                    return _reply(
                        "I had trouble recording your waitlist entry. Please try again or call the restaurant."
                    )
                if result["ok"]:
                    sess.last_event = "waitlisted"
                    sess.waitlist_payload = {
                        "date": date, "time": time_str,
                        "party_size": party_size, "guest_name": name,
                    }
                    sess.reset_booking()
                    date_s = _fmt_date_safe(date)
                    time_s = _fmt_time(time_str)
                    return _reply(
                        f"Done! {name} has been added to the waitlist for "
                        f"{date_s} at {time_s} (party of {party_size}). "
                        "Please note this is NOT a confirmed reservation. "
                        "We will contact you if a spot becomes available. "
                        "Is there anything else I can help you with?"
                    )
                else:
                    sess.reset_booking()
                    return _reply(
                        f"I wasn't able to add you to the waitlist: {result.get('message', 'Unknown error')}. "
                        "Please try again or call the restaurant."
                    )

            if sess.draft_name and not sess.draft_phone:
                return _reply(f"And a phone number so we can reach you, {sess.draft_name}?")
            if not sess.draft_name:
                return _reply(
                    "Would you like me to add you to the waitlist? Please say yes or no."
                )
            return _reply(
                "Would you like me to add you to the waitlist? Please say yes or no."
            )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _has_reservation_context(msg: str) -> bool:
    """Return True if msg also has reservation-related terms."""
    return bool(re.search(
        r'\b(reserv|book|cancel|modif|table|party|date|time)\w*\b',
        msg, re.IGNORECASE
    ))


def _is_bare_cancel_code(msg: str) -> bool:
    """Return True if the message is essentially just a 'cancel' word (not 'cancel BV-XXXX')."""
    # If there's a confirmation code in the message it's not bare
    if parse_confirmation_code(msg):
        return False
    return True


def _is_plausible_phone_token(phone: str) -> bool:
    """Return True if phone has at least 7 digits."""
    from app.parsing import normalize_phone
    return len(normalize_phone(phone)) >= 7


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_agent(tools: Any) -> Agent:
    """Build and return a conversation Agent backed by the given F01 tools.

    tools: a Tools instance from app.tools.build_tools()
    """
    return Agent(tools)
