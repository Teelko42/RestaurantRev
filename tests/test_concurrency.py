"""Concurrency and persistence tests.

Tests:
- Two threads compete for the last feasible table combination in a slot;
  exactly one commits and the other gets unavailable/conflict.
- No duplicate (table_id, date, time) rows after the race.
- Restart persistence: write a reservation, reopen connection, read it back.
"""
from __future__ import annotations

import threading
from typing import List, Tuple

import pytest

from app.db import connect, init_db, seed_if_empty
from app.repository import free_tables_for_slot
from app.reservation_service import ReservationService
from app.schemas import ConflictError, DomainError, UnavailableError

TOMORROW = "2026-06-17"  # Wednesday


# ---------------------------------------------------------------------------
# Race test — two threads compete for the last tables in a slot
# ---------------------------------------------------------------------------

class TestConcurrency:
    def _fill_slot_leaving_one_2top(
        self,
        service: ReservationService,
        date: str,
        time: str,
    ) -> None:
        """Fill a slot until only one 2-top table remains free."""
        # We have 4×2, 6×4, 2×6. Fill all 6-tops and 4-tops, leaving 2-tops.
        # Book party-of-6 (one per 6-top)
        for i, phone in enumerate(["555-C001", "555-C002"]):
            try:
                service.create_reservation(date, time, 6, f"BigParty{i}", phone)
            except DomainError:
                pass

        # Book party-of-4 (one per 4-top)
        for i, phone in enumerate(
            ["555-C010", "555-C011", "555-C012", "555-C013", "555-C014", "555-C015"]
        ):
            try:
                service.create_reservation(date, time, 4, f"MedParty{i}", phone)
            except DomainError:
                pass

        # Book 2-tops: leave exactly ONE free (3 of 4)
        for i, phone in enumerate(["555-C020", "555-C021", "555-C022"]):
            try:
                service.create_reservation(date, time, 2, f"SmallParty{i}", phone)
            except DomainError:
                pass

    def test_race_one_winner(self, settings, fixed_clock, tmp_path):
        """Two threads compete for the last 2-top; exactly one should win."""
        service = ReservationService(settings, fixed_clock)

        # Init and seed
        conn0 = connect(settings.db_path)
        init_db(conn0)
        seed_if_empty(conn0, fixed_clock, settings)
        conn0.close()

        # Fill the slot leaving one 2-top free
        self._fill_slot_leaving_one_2top(service, TOMORROW, "21:00")

        results: List[Tuple[bool, str]] = []  # (success, code_or_error_code)
        errors: List[Exception] = []

        def try_book(phone: str, name: str) -> None:
            svc = ReservationService(settings, fixed_clock)
            try:
                rsv = svc.create_reservation(TOMORROW, "21:00", 2, name, phone)
                results.append((True, rsv.confirmation_code))
            except (UnavailableError, ConflictError) as exc:
                results.append((False, exc.error_code))
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=try_book, args=("555-RACE1", "Racer One"))
        t2 = threading.Thread(target=try_book, args=("555-RACE2", "Racer Two"))

        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        assert not errors, f"Unexpected exceptions in threads: {errors}"
        assert len(results) == 2, f"Expected 2 results, got: {results}"

        successes = [r for r in results if r[0]]
        failures = [r for r in results if not r[0]]

        assert len(successes) == 1, f"Expected exactly 1 winner, got: {results}"
        assert len(failures) == 1, f"Expected exactly 1 loser, got: {results}"
        assert failures[0][1] in ("unavailable", "conflict"), (
            f"Expected unavailable or conflict, got: {failures[0][1]}"
        )

    def test_no_duplicate_table_assignments(self, settings, fixed_clock):
        """After a race, no duplicate (table_id, date, time) rows must exist."""
        service = ReservationService(settings, fixed_clock)

        conn0 = connect(settings.db_path)
        init_db(conn0)
        seed_if_empty(conn0, fixed_clock, settings)
        conn0.close()

        # Fill slot leaving one 2-top
        self._fill_slot_leaving_one_2top(service, TOMORROW, "20:00")

        def try_book(phone: str, name: str) -> None:
            svc = ReservationService(settings, fixed_clock)
            try:
                svc.create_reservation(TOMORROW, "20:00", 2, name, phone)
            except DomainError:
                pass

        t1 = threading.Thread(target=try_book, args=("555-DUP1", "DupOne"))
        t2 = threading.Thread(target=try_book, args=("555-DUP2", "DupTwo"))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        # Check for duplicates
        conn = connect(settings.db_path)
        try:
            rows = conn.execute(
                """
                SELECT table_id, date, time, COUNT(*) as n
                FROM reservation_tables
                GROUP BY table_id, date, time
                HAVING COUNT(*) > 1
                """
            ).fetchall()
            assert rows == [], (
                f"Duplicate (table_id, date, time) entries found: {[dict(r) for r in rows]}"
            )
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Restart persistence test
# ---------------------------------------------------------------------------

class TestPersistence:
    def test_reservation_survives_connection_close(self, settings, fixed_clock):
        """Write a reservation, close the connection, reopen, verify it's there."""
        service = ReservationService(settings, fixed_clock)

        # Init + seed
        conn0 = connect(settings.db_path)
        init_db(conn0)
        seed_if_empty(conn0, fixed_clock, settings)
        conn0.close()

        # Create a reservation
        rsv = service.create_reservation(
            TOMORROW, "19:00", 2, "Persisted Guest", "555-PERS1"
        )
        code = rsv.confirmation_code

        # Open a brand-new connection and verify
        conn2 = connect(settings.db_path)
        try:
            row = conn2.execute(
                "SELECT * FROM reservations WHERE confirmation_code = ?", (code,)
            ).fetchone()
            assert row is not None, "Reservation not found after reconnect"
            assert row["guest_name"] == "Persisted Guest"
            assert row["status"] == "confirmed"
            assert row["notes"] == ""

            # Table assignments also persisted
            tables = conn2.execute(
                "SELECT table_id FROM reservation_tables WHERE confirmation_code = ?", (code,)
            ).fetchall()
            assert len(tables) > 0, "No table assignments persisted"
        finally:
            conn2.close()

    def test_bv_demo_persists_and_has_table_assignment(self, seeded_db):
        """BV-DEMO must exist with a real table assignment after seed."""
        row = seeded_db.execute(
            "SELECT * FROM reservations WHERE confirmation_code = 'BV-DEMO'"
        ).fetchone()
        assert row is not None, "BV-DEMO not in seeded DB"
        assert row["status"] == "confirmed"
        assert row["party_size"] == 4
        assert row["guest_name"] == "Alex Rivera"
        assert row["phone"] == "555-0123"

        tables = seeded_db.execute(
            "SELECT table_id FROM reservation_tables WHERE confirmation_code = 'BV-DEMO'"
        ).fetchall()
        assert len(tables) > 0, "BV-DEMO has no table assignments"

    def test_table_inventory_count(self, seeded_db):
        """Exactly 4×2-top + 6×4-top + 2×6-top tables must be seeded."""
        counts = {
            row["capacity"]: row["n"]
            for row in seeded_db.execute(
                "SELECT capacity, COUNT(*) as n FROM restaurant_tables GROUP BY capacity"
            ).fetchall()
        }
        assert counts.get(2) == 4, f"Expected 4 two-tops, got {counts.get(2)}"
        assert counts.get(4) == 6, f"Expected 6 four-tops, got {counts.get(4)}"
        assert counts.get(6) == 2, f"Expected 2 six-tops, got {counts.get(6)}"

    def test_bv_demo_not_seeded_twice(self, settings, fixed_clock):
        """seed_if_empty must not create a second BV-DEMO row."""
        conn = connect(settings.db_path)
        try:
            init_db(conn)
            seed_if_empty(conn, fixed_clock, settings)
            seed_if_empty(conn, fixed_clock, settings)  # second call — idempotent

            count = conn.execute(
                "SELECT COUNT(*) as n FROM reservations WHERE confirmation_code = 'BV-DEMO'"
            ).fetchone()["n"]
            assert count == 1, f"Expected 1 BV-DEMO row, got {count}"
        finally:
            conn.close()

    def test_cancelled_bv_demo_not_resurrected(self, settings, fixed_clock):
        """If BV-DEMO is cancelled, seed_if_empty must NOT recreate it."""
        conn = connect(settings.db_path)
        try:
            init_db(conn)
            seed_if_empty(conn, fixed_clock, settings)

            # Cancel BV-DEMO via direct SQL
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE reservations SET status='cancelled' WHERE confirmation_code='BV-DEMO'"
            )
            conn.execute("COMMIT")

            # Run seed again — must not resurect
            seed_if_empty(conn, fixed_clock, settings)

            row = conn.execute(
                "SELECT status FROM reservations WHERE confirmation_code='BV-DEMO'"
            ).fetchone()
            assert row is not None
            assert row["status"] == "cancelled", "BV-DEMO was resurrected after cancel!"
        finally:
            conn.close()
