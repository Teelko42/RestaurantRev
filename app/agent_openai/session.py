"""Server-side session state for the OpenAI orchestrator.

This is the source of truth for conversation state (the app does NOT depend on
OpenAI-hosted state; we send a bounded transcript + this snapshot each turn).

It carries two things:

  1. ``history`` — a bounded list of plain {role, content} turns (text only) used
     to rebuild the model input each turn.
  2. an authoritative UI snapshot (draft, availability, pending cancel, last
     committed reservation, …) that is updated ONLY from real tool results and
     validated draft values.

``build_state()`` projects that snapshot into the exact UI view-model the existing
frontend consumes. To guarantee zero drift from the deterministic engine's card
contract, it populates a throwaway ``app.agent._Session`` and reuses the very same
``Agent._build_state`` projection the frontend was built against.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from app.agent import Agent, _Session, _empty_state, _view_reservation


class OpenAISession:
    """Per-session conversation + UI state for the OpenAI agent."""

    def __init__(self, max_history_messages: int = 30) -> None:
        self._max_history = max_history_messages

        # Bounded transcript (text only) used to build model input each turn.
        self.history: List[Dict[str, str]] = []

        # --- authoritative UI snapshot ---
        self.intent: Optional[str] = None          # book|modify|cancel|lookup|None
        self.phase: str = "idle"

        # Validated draft (display only; tool results override committed state).
        self.draft: Dict[str, Any] = {
            "date": None, "time": None, "party_size": None,
            "guest_name": None, "phone": None, "notes": "",
        }

        # Last availability tool outcome (drives availability/alternatives cards).
        self.avail_checked: bool = False
        self.avail_ok: bool = False
        self.avail_alternatives: List[Dict[str, Any]] = []

        # Pre-commit review card driver for booking ("confirm_book") — purely a
        # display affordance; the create still re-validates on the tool call.
        self.pending_confirm: Optional[str] = None

        # Modify flow display state.
        self.mod_code: Optional[str] = None
        self.mod_reservation: Optional[Dict[str, Any]] = None
        self.mod_changes: Optional[Dict[str, Any]] = None

        # Cancel flow + server-enforced confirmation gate.
        self.cancel_code: Optional[str] = None
        self.cancel_reservation: Optional[Dict[str, Any]] = None
        # pending_cancel: {"code": str, "expires_at": float} — set by the
        # dispatcher when a cancellation is staged; required before execution.
        self.pending_cancel: Optional[Dict[str, Any]] = None

        # Last committed result (persists across the per-flow resets for the UI).
        self.last_reservation: Optional[Dict[str, Any]] = None
        self.last_action: Optional[str] = None       # confirmed|modified|cancelled|found
        self.last_changes: Optional[Dict[str, Any]] = None
        self.last_event: Optional[str] = None         # transient, one turn only
        self.waitlist_payload: Optional[Dict[str, Any]] = None

        # Idempotency cache for mutations within a turn: key -> envelope.
        self.mutation_cache: Dict[str, Any] = {}

    # ------------------------------------------------------------------ #
    # Transcript                                                          #
    # ------------------------------------------------------------------ #

    def add_user(self, text: str) -> None:
        self.history.append({"role": "user", "content": text})
        self._trim()

    def add_assistant(self, text: str) -> None:
        self.history.append({"role": "assistant", "content": text})
        self._trim()

    def _trim(self) -> None:
        if len(self.history) > self._max_history:
            self.history = self.history[-self._max_history:]

    def reset_turn_signals(self) -> None:
        """Clear the one-turn transient signals at the start of each turn."""
        self.last_event = None

    # ------------------------------------------------------------------ #
    # Cancellation gate helpers                                           #
    # ------------------------------------------------------------------ #

    def stage_cancel(self, code: str, ttl_seconds: float, now: float) -> None:
        self.pending_cancel = {"code": code, "expires_at": now + ttl_seconds}

    def has_valid_pending_cancel(self, code: str, now: float) -> bool:
        pc = self.pending_cancel
        return bool(pc and pc.get("code") == code and pc.get("expires_at", 0) > now)

    def clear_cancel(self) -> None:
        self.pending_cancel = None
        self.cancel_code = None
        self.cancel_reservation = None

    # ------------------------------------------------------------------ #
    # UI projection                                                       #
    # ------------------------------------------------------------------ #

    def build_state(self) -> Dict[str, Any]:
        """Project the snapshot into the frontend's UI view-model.

        Reuses ``Agent._build_state`` (it reads only the session object) so the
        card/details/workflow contract is byte-for-byte the same one the existing
        frontend and tests were written against.
        """
        s = _Session()
        s.intent = self.intent
        s.draft_date = self.draft.get("date")
        s.draft_time = self.draft.get("time")
        s.draft_party = self.draft.get("party_size")
        s.draft_name = self.draft.get("guest_name")
        s.draft_phone = self.draft.get("phone")
        s.draft_notes = self.draft.get("notes") or ""
        s.avail_checked = self.avail_checked
        s.avail_ok = self.avail_ok
        s.avail_alternatives = self.avail_alternatives
        s.pending_confirm = self.pending_confirm
        s.mod_code = self.mod_code
        s.mod_reservation = self.mod_reservation
        s.mod_changes = self.mod_changes
        s.cancel_code = self.cancel_code
        s.cancel_reservation = self.cancel_reservation
        s.last_reservation = self.last_reservation
        s.last_action = self.last_action
        s.last_changes = self.last_changes
        s.last_event = self.last_event
        s.waitlist_payload = self.waitlist_payload
        return Agent._build_state(None, s)


def empty_state() -> Dict[str, Any]:
    """The 'ready' UI view-model for a session that has not started."""
    return _empty_state()


def view_reservation(r: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Display-formatted reservation view (phone in full)."""
    return _view_reservation(r)


def now_seconds() -> float:
    """Monotonic-ish wall clock used for pending-cancel TTLs (testable seam)."""
    return time.time()
