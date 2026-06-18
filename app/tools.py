"""Public tool surface — the five tools F02 (agent) imports.

Each tool:
  - Calls the service layer.
  - Emits a structured log line (INFO) on invocation and outcome.
  - Logs phone numbers in full (masking disabled).
  - Never logs full notes or chat text.
  - Returns the exact CONTRACTS.md shapes.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from app.clock import Clock
from app.config import Settings
from app.db import connect, init_db, seed_if_empty
from app.reservation_service import ReservationService
from app.schemas import (
    AlreadyCancelledError,
    AvailabilityResult,
    ConflictError,
    DomainError,
    DuplicateGuestDateError,
    NotFoundError,
    Reservation,
    ToolResult,
    UnavailableError,
    ValidationError,
)

log = logging.getLogger(__name__)


class Tools:
    """Bound tool object. F02 receives one of these from build_tools()."""

    def __init__(self, service: ReservationService) -> None:
        self._svc = service

    # ------------------------------------------------------------------
    # check_availability
    # ------------------------------------------------------------------

    def check_availability(
        self,
        date: str,
        time: str,
        party_size: int,
        exclude_confirmation_code: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Check slot availability and return AvailabilityResult as dict.

        exclude_confirmation_code: used by modify to allow same-slot reallocation.
        An unknown/cancelled code behaves like None (no error raised).
        """
        log.info(
            "tool=check_availability date=%s time=%s party=%s exclude=%s",
            date,
            time,
            party_size,
            exclude_confirmation_code,
        )
        result = self._svc.check_availability(date, time, party_size, exclude_confirmation_code)
        log.info(
            "tool=check_availability result=available:%s alternatives:%d",
            result.available,
            len(result.alternatives),
        )
        return result.to_dict()

    # ------------------------------------------------------------------
    # create_reservation
    # ------------------------------------------------------------------

    def create_reservation(
        self,
        date: str,
        time: str,
        party_size: int,
        guest_name: str,
        phone: str,
        notes: str = "",
    ) -> Dict[str, Any]:
        """Create a reservation. Returns ToolResult as dict."""
        log.info(
            "tool=create_reservation date=%s time=%s party=%s guest=%s phone=%s",
            date,
            time,
            party_size,
            guest_name,
            phone,
        )
        try:
            rsv = self._svc.create_reservation(
                date, time, party_size, guest_name, phone, notes
            )
            log.info(
                "tool=create_reservation status=ok code=%s party=%s",
                rsv.confirmation_code,
                rsv.party_size,
            )
            return ToolResult(
                ok=True,
                error_code=None,
                message=f"Reservation confirmed. Code: {rsv.confirmation_code}",
                reservation=rsv,
            ).to_dict()
        except DomainError as exc:
            log.info("tool=create_reservation status=error error_code=%s", exc.error_code)
            return ToolResult(
                ok=False,
                error_code=exc.error_code,
                message=exc.message,
                reservation=None,
            ).to_dict()

    # ------------------------------------------------------------------
    # get_reservation
    # ------------------------------------------------------------------

    def get_reservation(self, confirmation_code: str) -> Optional[Dict[str, Any]]:
        """Look up a reservation by code. Returns Reservation dict or None."""
        log.info("tool=get_reservation code=%s", confirmation_code)
        rsv = self._svc.get_reservation(confirmation_code)
        if rsv is None:
            log.info("tool=get_reservation status=not_found code=%s", confirmation_code)
            return None
        log.info(
            "tool=get_reservation status=found code=%s guest=%s",
            rsv.confirmation_code,
            rsv.guest_name,
        )
        return rsv.to_dict()

    # ------------------------------------------------------------------
    # modify_reservation
    # ------------------------------------------------------------------

    def modify_reservation(
        self,
        confirmation_code: str,
        changes: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Modify a reservation. Returns ToolResult as dict."""
        # Log change keys (phone in full); notes values stay redacted.
        safe_changes = {k: v for k, v in changes.items() if k != "notes"}
        if "notes" in changes:
            safe_changes["notes"] = "<redacted>"
        log.info(
            "tool=modify_reservation code=%s changes=%s",
            confirmation_code,
            safe_changes,
        )
        try:
            rsv = self._svc.modify_reservation(confirmation_code, changes)
            log.info(
                "tool=modify_reservation status=ok code=%s",
                rsv.confirmation_code,
            )
            return ToolResult(
                ok=True,
                error_code=None,
                message=f"Reservation {rsv.confirmation_code} updated successfully.",
                reservation=rsv,
            ).to_dict()
        except AlreadyCancelledError as exc:
            log.info("tool=modify_reservation status=error error_code=%s", exc.error_code)
            return ToolResult(
                ok=False,
                error_code=exc.error_code,
                message=exc.message,
                reservation=exc.reservation,
            ).to_dict()
        except DomainError as exc:
            log.info("tool=modify_reservation status=error error_code=%s", exc.error_code)
            return ToolResult(
                ok=False,
                error_code=exc.error_code,
                message=exc.message,
                reservation=None,
            ).to_dict()

    # ------------------------------------------------------------------
    # cancel_reservation
    # ------------------------------------------------------------------

    def cancel_reservation(self, confirmation_code: str) -> Dict[str, Any]:
        """Cancel a reservation. Returns ToolResult as dict."""
        log.info("tool=cancel_reservation code=%s", confirmation_code)
        try:
            rsv = self._svc.cancel_reservation(confirmation_code)
            log.info(
                "tool=cancel_reservation status=ok code=%s",
                rsv.confirmation_code,
            )
            return ToolResult(
                ok=True,
                error_code=None,
                message=f"Reservation {rsv.confirmation_code} has been cancelled.",
                reservation=rsv,
            ).to_dict()
        except AlreadyCancelledError as exc:
            log.info("tool=cancel_reservation status=already_cancelled code=%s", confirmation_code)
            return ToolResult(
                ok=False,
                error_code=exc.error_code,
                message=exc.message,
                reservation=exc.reservation,
            ).to_dict()
        except DomainError as exc:
            log.info("tool=cancel_reservation status=error error_code=%s", exc.error_code)
            return ToolResult(
                ok=False,
                error_code=exc.error_code,
                message=exc.message,
                reservation=None,
            ).to_dict()

    # ------------------------------------------------------------------
    # lookup_by_name_and_date (agent helper)
    # ------------------------------------------------------------------

    def lookup_by_name_and_date(
        self,
        guest_name: str,
        date: str,
    ) -> list:
        """Find confirmed reservations by name+date. Returns list of Reservation dicts.

        0 items = not found; 1 = unique; 2+ = ambiguous (agent should ask for code).
        """
        log.info("tool=lookup_by_name_and_date guest=%s date=%s", guest_name, date)
        results = self._svc.lookup_by_name_and_date(guest_name, date)
        log.info("tool=lookup_by_name_and_date count=%d", len(results))
        return [r.to_dict() for r in results]

    # ------------------------------------------------------------------
    # add_to_waitlist (ST-1)
    # ------------------------------------------------------------------

    def add_to_waitlist(
        self,
        date: str,
        time: str,
        party_size: int,
        guest_name: str,
        phone: str,
        notes: str = "",
    ) -> Dict[str, Any]:
        """Add a guest to the waitlist for a fully-booked slot.

        Returns {ok, error_code, message, entry} where entry is the waitlist row
        or None on error. Logs the phone in full; never logs notes.

        This is NOT a confirmed reservation. metadata.confirmation_code stays null.
        """
        log.info(
            "tool=add_to_waitlist date=%s time=%s party=%s guest=%s phone=%s",
            date,
            time,
            party_size,
            guest_name,
            phone,
        )
        try:
            entry = self._svc.add_to_waitlist(date, time, party_size, guest_name, phone, notes)
            log.info(
                "tool=add_to_waitlist status=ok id=%s date=%s time=%s phone=%s",
                entry["id"],
                date,
                time,
                phone,
            )
            log.info(
                "waitlist notify (hypothetical): would text %s for %s %s party of %s",
                phone,
                date,
                time,
                party_size,
            )
            return {
                "ok": True,
                "error_code": None,
                "message": (
                    f"You've been added to the waitlist for {date} at {time} "
                    f"(party of {party_size}). This is NOT a confirmed reservation. "
                    "We will contact you if a spot opens up."
                ),
                "entry": entry,
            }
        except ValidationError as exc:
            log.info("tool=add_to_waitlist status=error error_code=%s", exc.error_code)
            return {
                "ok": False,
                "error_code": exc.error_code,
                "message": exc.message,
                "entry": None,
            }
        except DomainError as exc:
            log.info("tool=add_to_waitlist status=error error_code=%s", exc.error_code)
            return {
                "ok": False,
                "error_code": exc.error_code,
                "message": exc.message,
                "entry": None,
            }


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_tools(settings: Settings, clock: Clock) -> Tools:
    """Construct a Tools instance backed by a fully initialized DB.

    This is the DI entry point for F02 (agent) and tests.
    Initializes the DB schema and seeds default data if the DB is empty.
    """
    conn = connect(settings.db_path)
    try:
        init_db(conn)
        seed_if_empty(conn, clock, settings)
    finally:
        conn.close()

    service = ReservationService(settings, clock)
    return Tools(service)
