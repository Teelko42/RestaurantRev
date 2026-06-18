"""Reservation service — business rules + atomic DB operations.

Inject Settings and Clock for testability.
Never call datetime.now() directly; always use self._clock.
"""
from __future__ import annotations

import datetime
import logging
import secrets
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from app import allocation as alloc
from app import repository as repo
from app.clock import Clock
from app.config import Settings
from app.db import connect
from app.schemas import (
    AlreadyCancelledError,
    Alternative,
    AvailabilityResult,
    ConflictError,
    DuplicateGuestDateError,
    NotFoundError,
    Reservation,
    ToolResult,
    UnavailableError,
    ValidationError,
    serialize_reservation,
)

log = logging.getLogger(__name__)

# Alphabet for confirmation codes — excludes confusable chars: 0, O, 1, I, L
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_RESERVED_CODES = {"BV-DEMO"}


def _normalize_phone(phone: str) -> str:
    """Strip all non-digit characters."""
    return "".join(c for c in phone if c.isdigit())


def _parse_time_to_minutes(time_str: str) -> int:
    """Parse 'HH:MM' to minutes since midnight."""
    h, m = time_str.split(":")
    return int(h) * 60 + int(m)


def _minutes_to_time(minutes: int) -> str:
    """Convert minutes since midnight to 'HH:MM'."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


class ReservationService:
    """All business logic for reservations. Injectable via settings + clock."""

    def __init__(self, settings: Settings, clock: Clock) -> None:
        self._settings = settings
        self._clock = clock

    def _connect(self) -> sqlite3.Connection:
        return connect(self._settings.db_path)

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate_slot(
        self,
        date: str,
        time: str,
        party_size: int,
        exclude_code: Optional[str] = None,
    ) -> None:
        """Enforce BR-1..BR-6. Raises ValidationError with a useful message."""
        settings = self._settings

        # BR-4: party size >= 1
        if party_size < 1:
            raise ValidationError("Party size must be at least 1.")

        # BR-3: party size <= max_party
        if party_size > settings.max_party:
            raise ValidationError(
                f"Party size {party_size} exceeds maximum of {settings.max_party}. "
                "Please call the restaurant for larger parties."
            )

        # Parse date
        try:
            slot_date = datetime.date.fromisoformat(date)
        except (ValueError, TypeError):
            raise ValidationError(f"Invalid date format: {date!r}. Use YYYY-MM-DD.")

        # BR-1: Tue–Sun only (weekday 0=Mon, 6=Sun)
        if slot_date.weekday() == 0:  # Monday
            raise ValidationError(
                f"The restaurant is closed on Mondays. Please choose Tuesday–Sunday."
            )

        # Parse time
        try:
            h_str, m_str = time.split(":")
            hour, minute = int(h_str), int(m_str)
        except (ValueError, AttributeError):
            raise ValidationError(f"Invalid time format: {time!r}. Use HH:MM.")

        # BR-2: 30-minute slot increments
        if minute not in (0, 30):
            raise ValidationError(
                f"Reservations are available at 30-minute intervals "
                f"(e.g. 17:00, 17:30, 18:00). {time!r} is not a valid slot."
            )

        # Operating hours: 17:00–21:30 (22:00 is closing, not bookable)
        slot_minutes = hour * 60 + minute
        open_minutes = 17 * 60   # 17:00
        last_slot_minutes = 21 * 60 + 30  # 21:30

        if slot_minutes < open_minutes or slot_minutes > last_slot_minutes:
            raise ValidationError(
                f"Reservations are available from 17:00 to 21:30. "
                f"{time!r} is outside operating hours."
            )

        # Now check date-time constraints vs "now"
        now_local = self._clock.now_local(settings)
        today = now_local.date()

        # BR-5: not in the past
        if slot_date < today:
            raise ValidationError("Reservations cannot be made for past dates.")

        if slot_date == today:
            # Must be strictly in the future (minutes)
            current_minutes = now_local.hour * 60 + now_local.minute
            if slot_minutes <= current_minutes:
                raise ValidationError(
                    f"The {time} slot today is in the past. "
                    "Please choose a later time today or a future date."
                )

        # BR-6: not more than max_days_ahead days ahead
        delta = (slot_date - today).days
        if delta > settings.max_days_ahead:
            raise ValidationError(
                f"Reservations can be made at most {settings.max_days_ahead} days in advance. "
                f"{date} is {delta} days away."
            )

    # ------------------------------------------------------------------
    # Code generation
    # ------------------------------------------------------------------

    def generate_code(self) -> str:
        """Generate a unique BV-XXXX confirmation code, retrying on collision."""
        conn = self._connect()
        try:
            for _ in range(100):
                suffix = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
                code = f"BV-{suffix}"
                if code in _RESERVED_CODES:
                    continue
                existing = repo.get_reservation_by_code(conn, code)
                if existing is None:
                    return code
            raise RuntimeError("Failed to generate unique code after 100 attempts")
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Availability
    # ------------------------------------------------------------------

    def check_availability(
        self,
        date: str,
        time: str,
        party_size: int,
        exclude_code: Optional[str] = None,
    ) -> AvailabilityResult:
        """Check if the requested slot is available and compute real alternatives.

        exclude_code: if provided, that reservation's tables are treated as free
                      (used during modify to allow same-slot reallocation).
                      An unknown/cancelled code behaves like None (no error raised).

        Blocked slots: if the requested slot is blocked, available=False and
                       alternatives will not include any blocked slots.
        """
        # Validate business rules first; if invalid, return available=False, alts=[]
        try:
            self.validate_slot(date, time, party_size)
        except ValidationError:
            return AvailabilityResult(
                available=False,
                date=date,
                time=time,
                party_size=party_size,
                alternatives=[],
            )

        conn = self._connect()
        try:
            # Check if slot is admin-blocked
            if repo.is_slot_blocked(conn, date, time):
                return AvailabilityResult(
                    available=False,
                    date=date,
                    time=time,
                    party_size=party_size,
                    alternatives=self._compute_alternatives(conn, date, time, party_size, exclude_code),
                )

            # Check main slot
            free = repo.free_tables_for_slot(conn, date, time, exclude_code)
            assigned = alloc.allocate(free, party_size)
            available = assigned is not None

            # Compute alternatives only when requested slot is unavailable
            alternatives: List[Alternative] = []
            if not available:
                alternatives = self._compute_alternatives(conn, date, time, party_size, exclude_code)

            return AvailabilityResult(
                available=available,
                date=date,
                time=time,
                party_size=party_size,
                alternatives=alternatives,
            )
        finally:
            conn.close()

    def _compute_alternatives(
        self,
        conn: sqlite3.Connection,
        date: str,
        time: str,
        party_size: int,
        exclude_code: Optional[str],
    ) -> List[Alternative]:
        """Find real allocatable alternative slots within ±90 minutes of requested time."""
        requested_minutes = _parse_time_to_minutes(time)
        open_minutes = 17 * 60       # 17:00
        last_slot_minutes = 21 * 60 + 30  # 21:30

        # Generate all valid slots within ±90 minutes (excluding requested slot)
        candidates: List[Tuple[int, str]] = []  # (abs_diff, time_str)
        m = open_minutes
        while m <= last_slot_minutes:
            t_str = _minutes_to_time(m)
            if m != requested_minutes:
                diff = abs(m - requested_minutes)
                if diff <= 90:
                    candidates.append((diff, t_str))
            m += 30

        # Sort: ascending diff, tie-break = earlier time first (already in minute order so stable)
        candidates.sort(key=lambda x: (x[0], x[1]))

        # Filter to genuinely allocatable, non-blocked slots
        result: List[Alternative] = []
        for _diff, alt_time in candidates:
            # Validate business rules (also checks weekday, hours — reusing date)
            try:
                self.validate_slot(date, alt_time, party_size)
            except ValidationError:
                continue
            # Skip admin-blocked alternative slots
            if repo.is_slot_blocked(conn, date, alt_time):
                continue
            free = repo.free_tables_for_slot(conn, date, alt_time, exclude_code)
            if alloc.allocate(free, party_size) is not None:
                result.append(Alternative(date=date, time=alt_time))

        return result

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def create_reservation(
        self,
        date: str,
        time: str,
        party_size: int,
        guest_name: str,
        phone: str,
        notes: str = "",
    ) -> Reservation:
        """Create and persist a reservation inside a BEGIN IMMEDIATE transaction.

        Re-validates and re-allocates inside the transaction — never trusts a
        prior check_availability. Raises domain errors on failure.
        """
        settings = self._settings

        # Validate inputs outside the transaction first (fast path)
        guest_name = guest_name.strip()
        if not guest_name:
            raise ValidationError("Guest name cannot be empty.")
        if len(guest_name) > settings.max_name_len:
            raise ValidationError(f"Guest name must be at most {settings.max_name_len} characters.")

        phone = phone.strip()
        if not phone:
            raise ValidationError("Phone number cannot be empty.")
        if len(phone) > settings.max_phone_len:
            raise ValidationError(f"Phone number must be at most {settings.max_phone_len} characters.")

        if notes is None:
            notes = ""
        notes = notes.strip()
        if len(notes) > settings.max_notes_len:
            raise ValidationError(f"Notes must be at most {settings.max_notes_len} characters.")

        self.validate_slot(date, time, party_size)

        phone_normalized = _normalize_phone(phone)

        # Generate a code before the transaction (check is advisory; PK enforces)
        code = self.generate_code()

        now_utc = self._clock.now_utc()
        created_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")

            # Re-validate inside transaction
            self.validate_slot(date, time, party_size)

            # Check block inside transaction (prevents race with concurrent block)
            if repo.is_slot_blocked(conn, date, time):
                conn.execute("ROLLBACK")
                raise UnavailableError(
                    f"The {time} slot on {date} has been blocked by the restaurant and is not available for booking."
                )

            # BR-8: one confirmed reservation per phone+date
            if repo.confirmed_exists_for_phone_date(conn, phone_normalized, date):
                conn.execute("ROLLBACK")
                raise DuplicateGuestDateError(
                    "A confirmed reservation already exists for this phone number on that date. "
                    "Only one reservation per guest per day is allowed."
                )

            # Re-allocate inside transaction
            free = repo.free_tables_for_slot(conn, date, time)
            assigned = alloc.allocate(free, party_size)
            if assigned is None:
                conn.execute("ROLLBACK")
                raise UnavailableError(
                    f"Sorry, no tables are available for a party of {party_size} at {time} on {date}."
                )

            # Insert reservation
            try:
                repo.insert_reservation(
                    conn, code, date, time, party_size,
                    guest_name, phone, phone_normalized,
                    notes, "confirmed", created_at, created_at,
                )
                repo.assign_tables(conn, assigned, date, time, code)
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                conn.execute("ROLLBACK")
                msg = str(exc).lower()
                if "phone_normalized" in msg or "uidx_confirmed_phone_date" in msg:
                    raise DuplicateGuestDateError(
                        "A confirmed reservation already exists for this phone number on that date."
                    ) from exc
                raise ConflictError(
                    "A database conflict occurred. The slot may have just been taken. Please try again."
                ) from exc

            return Reservation(
                confirmation_code=code,
                date=date,
                time=time,
                party_size=party_size,
                guest_name=guest_name,
                phone=phone,
                notes=notes,
                status="confirmed",
                created_at=created_at,
            )
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Modify
    # ------------------------------------------------------------------

    def modify_reservation(
        self,
        confirmation_code: str,
        changes: Dict[str, Any],
    ) -> Reservation:
        """Modify a reservation atomically.

        changes keys ⊆ {date, time, party_size, guest_name, phone, notes}.
        Only present keys change; absent keys keep current values.
        notes="" explicitly clears; notes absent keeps existing.
        Fully re-validated + re-allocated atomically.
        """
        settings = self._settings
        code = confirmation_code.upper()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")

            # Fetch current reservation inside the txn
            row = repo.get_reservation_by_code(conn, code)
            if row is None:
                conn.execute("ROLLBACK")
                raise NotFoundError(f"No reservation found with code {confirmation_code!r}.")

            current = dict(row)

            if current["status"] == "cancelled":
                conn.execute("ROLLBACK")
                raise AlreadyCancelledError(
                    f"Reservation {confirmation_code} has already been cancelled.",
                    reservation=Reservation(**serialize_reservation(current)),
                )

            # Merge changes — notes special case: absent means keep, "" means clear
            new_date = changes.get("date", current["date"])
            new_time = changes.get("time", current["time"])
            new_party = changes.get("party_size", current["party_size"])
            new_name = changes.get("guest_name", current["guest_name"])
            new_phone = changes.get("phone", current["phone"])
            # notes: key present → use given value (even ""); key absent → keep existing
            if "notes" in changes:
                new_notes = changes["notes"] if changes["notes"] is not None else ""
            else:
                new_notes = current["notes"] or ""

            # Validate merged slot
            try:
                self.validate_slot(new_date, new_time, new_party)
            except ValidationError:
                conn.execute("ROLLBACK")
                raise

            # Check block on new slot inside transaction
            if repo.is_slot_blocked(conn, new_date, new_time):
                conn.execute("ROLLBACK")
                raise UnavailableError(
                    f"The {new_time} slot on {new_date} has been blocked by the restaurant and is not available for booking."
                )

            # Validate name/phone
            new_name = new_name.strip()
            if not new_name:
                conn.execute("ROLLBACK")
                raise ValidationError("Guest name cannot be empty.")
            if len(new_name) > settings.max_name_len:
                conn.execute("ROLLBACK")
                raise ValidationError(f"Guest name must be at most {settings.max_name_len} characters.")

            new_phone = new_phone.strip()
            if not new_phone:
                conn.execute("ROLLBACK")
                raise ValidationError("Phone number cannot be empty.")
            if len(new_phone) > settings.max_phone_len:
                conn.execute("ROLLBACK")
                raise ValidationError(f"Phone must be at most {settings.max_phone_len} characters.")

            if len(new_notes) > settings.max_notes_len:
                conn.execute("ROLLBACK")
                raise ValidationError(f"Notes must be at most {settings.max_notes_len} characters.")

            new_phone_normalized = _normalize_phone(new_phone)

            # BR-8: if phone or date changed, check uniqueness (exclude this code)
            if new_phone_normalized != current["phone_normalized"] or new_date != current["date"]:
                if repo.confirmed_exists_for_phone_date(conn, new_phone_normalized, new_date, exclude_code=code):
                    conn.execute("ROLLBACK")
                    raise DuplicateGuestDateError(
                        "A confirmed reservation already exists for this phone number on that date."
                    )

            # Re-allocate inside transaction, treating own tables as free
            free = repo.free_tables_for_slot(conn, new_date, new_time, exclude_code=code)
            assigned = alloc.allocate(free, new_party)
            if assigned is None:
                conn.execute("ROLLBACK")
                raise UnavailableError(
                    f"No tables available for a party of {new_party} at {new_time} on {new_date}."
                )

            # Release old table assignments and assign new ones
            try:
                repo.release_tables(conn, code)
                repo.assign_tables(conn, assigned, new_date, new_time, code)

                now_utc = self._clock.now_utc()
                updated_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

                db_fields: Dict[str, Any] = {
                    "date": new_date,
                    "time": new_time,
                    "party_size": new_party,
                    "guest_name": new_name,
                    "phone": new_phone,
                    "phone_normalized": new_phone_normalized,
                    "notes": new_notes,
                }
                repo.update_reservation_fields(conn, code, db_fields, updated_at)
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                conn.execute("ROLLBACK")
                msg = str(exc).lower()
                if "uidx_confirmed_phone_date" in msg or "phone_normalized" in msg:
                    raise DuplicateGuestDateError(
                        "A confirmed reservation already exists for this phone number on that date."
                    ) from exc
                raise ConflictError(
                    "A database conflict occurred. The slot may have just been taken."
                ) from exc

            return Reservation(
                confirmation_code=code,
                date=new_date,
                time=new_time,
                party_size=new_party,
                guest_name=new_name,
                phone=new_phone,
                notes=new_notes,
                status="confirmed",
                created_at=current["created_at"],
            )
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Cancel
    # ------------------------------------------------------------------

    def cancel_reservation(self, confirmation_code: str) -> Reservation:
        """Cancel a reservation. Idempotent-safe: already-cancelled raises AlreadyCancelled.

        Returns the (now-cancelled) Reservation on success.
        """
        code = confirmation_code.upper()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")

            row = repo.get_reservation_by_code(conn, code)
            if row is None:
                conn.execute("ROLLBACK")
                raise NotFoundError(f"No reservation found with code {confirmation_code!r}.")

            current = dict(row)

            if current["status"] == "cancelled":
                conn.execute("ROLLBACK")
                cancelled_rsv = Reservation(**serialize_reservation(current))
                raise AlreadyCancelledError(
                    f"Reservation {confirmation_code} has already been cancelled.",
                    reservation=cancelled_rsv,
                )

            now_utc = self._clock.now_utc()
            updated_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

            repo.release_tables(conn, code)
            repo.set_status(conn, code, "cancelled", updated_at)
            conn.execute("COMMIT")

            return Reservation(
                confirmation_code=code,
                date=current["date"],
                time=current["time"],
                party_size=current["party_size"],
                guest_name=current["guest_name"],
                phone=current["phone"],
                notes=current["notes"] or "",
                status="cancelled",
                created_at=current["created_at"],
            )
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Lookup helpers
    # ------------------------------------------------------------------

    def get_reservation(self, confirmation_code: str) -> Optional[Reservation]:
        """Look up a reservation by code. Returns None if not found."""
        conn = self._connect()
        try:
            row = repo.get_reservation_by_code(conn, confirmation_code.upper())
            if row is None:
                return None
            return Reservation(**serialize_reservation(dict(row)))
        finally:
            conn.close()

    def lookup_by_name_and_date(
        self,
        guest_name: str,
        date: str,
    ) -> List[Reservation]:
        """Find confirmed reservations by guest name and date.

        Returns 0 (not found), 1 (unique), or many (ambiguous — agent should ask for code).
        """
        conn = self._connect()
        try:
            rows = repo.find_by_name_and_date(conn, guest_name, date)
            return [Reservation(**serialize_reservation(dict(r))) for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Waitlist (ST-1)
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
        """Validate slot rules (BR-1..BR-6) and add an entry to the waitlist.

        Returns a dict with keys: id, date, time, party_size, guest_name,
        phone, phone_normalized, status ('waiting'), created_at.
        Raises ValidationError on invalid slot or input.
        """
        # Validate slot (BR-1..BR-6) — same rules as reservations
        self.validate_slot(date, time, party_size)

        guest_name = guest_name.strip()
        if not guest_name:
            raise ValidationError("Guest name cannot be empty.")

        phone = phone.strip()
        if not phone:
            raise ValidationError("Phone number cannot be empty.")

        phone_normalized = _normalize_phone(phone)

        now_utc = self._clock.now_utc()
        created_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row_id = repo.add_waitlist_entry(
                    conn, date, time, party_size, guest_name, phone, phone_normalized, created_at
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

        return {
            "id": row_id,
            "date": date,
            "time": time,
            "party_size": party_size,
            "guest_name": guest_name,
            "phone": phone,
            "phone_normalized": phone_normalized,
            "status": "waiting",
            "created_at": created_at,
        }

    def list_waitlist(self, date: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return waitlist entries, optionally filtered by date."""
        conn = self._connect()
        try:
            rows = repo.list_waitlist(conn, date)
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Admin block management (ST-3) — not exposed to guest chat
    # ------------------------------------------------------------------

    def block_slot(self, date: str, time: str, reason: str = "") -> None:
        """Block a slot so it is unavailable for new bookings.

        Idempotent — blocking an already-blocked slot is allowed (updates reason).
        Blocking a slot that has existing confirmed reservations is allowed;
        it only prevents NEW bookings (those reservations are unaffected).
        """
        self.validate_slot(date, time, 1)  # validate date/time business rules

        now_utc = self._clock.now_utc()
        created_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                repo.block_slot(conn, date, time, reason, created_at)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def unblock_slot(self, date: str, time: str) -> None:
        """Remove a block from a slot. No-op if not blocked."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                repo.unblock_slot(conn, date, time)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def list_blocked_slots(self) -> List[Dict[str, Any]]:
        """Return all currently blocked slots."""
        conn = self._connect()
        try:
            rows = repo.list_blocked(conn)
            return [dict(r) for r in rows]
        finally:
            conn.close()
