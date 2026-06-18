"""SQLite connection factory and schema initialization.

Key design choices:
- isolation_level=None → autocommit OFF; we use explicit BEGIN/COMMIT/ROLLBACK.
- BEGIN IMMEDIATE for all write transactions to prevent write-write races.
- PRAGMA foreign_keys=ON on every connection.
- busy_timeout=5000 ms so concurrent writers retry instead of failing immediately.
- UNIQUE(table_id, date, time) on reservation_tables prevents double-booking at DB level.
- Partial unique index enforces one confirmed reservation per (date, phone_normalized).
"""
from __future__ import annotations

import sqlite3
from typing import Optional

from app.clock import Clock


# ---------------------------------------------------------------------------
# Connection factory
# ---------------------------------------------------------------------------

def connect(db_path: str) -> sqlite3.Connection:
    """Open an SQLite connection with proper settings."""
    conn = sqlite3.connect(
        db_path,
        check_same_thread=False,
        timeout=5.0,
        isolation_level=None,  # manual transaction control
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


# ---------------------------------------------------------------------------
# Schema creation
# ---------------------------------------------------------------------------

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS restaurant_tables (
    table_id TEXT PRIMARY KEY,
    capacity INTEGER NOT NULL CHECK(capacity IN (2, 4, 6))
);

CREATE TABLE IF NOT EXISTS reservations (
    confirmation_code TEXT PRIMARY KEY,
    date              TEXT NOT NULL,
    time              TEXT NOT NULL,
    party_size        INTEGER NOT NULL,
    guest_name        TEXT NOT NULL,
    phone             TEXT NOT NULL,
    phone_normalized  TEXT NOT NULL,
    notes             TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL CHECK(status IN ('confirmed', 'cancelled')),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reservation_tables (
    table_id          TEXT NOT NULL REFERENCES restaurant_tables(table_id),
    date              TEXT NOT NULL,
    time              TEXT NOT NULL,
    confirmation_code TEXT NOT NULL REFERENCES reservations(confirmation_code) ON DELETE CASCADE,
    UNIQUE(table_id, date, time)
);

CREATE INDEX IF NOT EXISTS idx_reservations_date_status
    ON reservations(date, status);

CREATE INDEX IF NOT EXISTS idx_reservation_tables_slot
    ON reservation_tables(date, time);

CREATE UNIQUE INDEX IF NOT EXISTS uidx_confirmed_phone_date
    ON reservations(date, phone_normalized)
    WHERE status = 'confirmed';

CREATE TABLE IF NOT EXISTS blocked_slots (
    date       TEXT NOT NULL,
    time       TEXT NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (date, time)
);

CREATE TABLE IF NOT EXISTS waitlist (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    date             TEXT NOT NULL,
    time             TEXT NOT NULL,
    party_size       INTEGER NOT NULL,
    guest_name       TEXT NOT NULL,
    phone            TEXT NOT NULL,
    phone_normalized TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'waiting',
    created_at       TEXT NOT NULL
);
"""


def init_db(conn: sqlite3.Connection) -> None:
    """Create schema if not already present. Safe to call multiple times."""
    conn.executescript(_SCHEMA_SQL)


# ---------------------------------------------------------------------------
# Seed data
# ---------------------------------------------------------------------------

_TABLE_INVENTORY = (
    [("T2-01", 2), ("T2-02", 2), ("T2-03", 2), ("T2-04", 2)]
    + [("T4-01", 4), ("T4-02", 4), ("T4-03", 4), ("T4-04", 4), ("T4-05", 4), ("T4-06", 4)]
    + [("T6-01", 6), ("T6-02", 6)]
)


def seed_if_empty(conn: sqlite3.Connection, clock: Clock, settings: "Settings") -> None:  # type: ignore[name-defined]
    """Idempotent seed: tables + BV-DEMO reservation.

    Tables: inserted via INSERT OR IGNORE (safe to re-run).
    BV-DEMO: only inserted if no row with that code EVER existed (we never
             resurrect a cancelled/modified demo reservation).
    """
    # Delayed import to avoid circular — settings only used for date calc
    from app.config import Settings
    from app.allocation import allocate

    # --- Seed tables (idempotent) ---
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table_id, capacity in _TABLE_INVENTORY:
            conn.execute(
                "INSERT OR IGNORE INTO restaurant_tables (table_id, capacity) VALUES (?, ?)",
                (table_id, capacity),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    # --- Seed BV-DEMO only if it has never existed ---
    row = conn.execute(
        "SELECT 1 FROM reservations WHERE confirmation_code = 'BV-DEMO'",
    ).fetchone()
    if row is not None:
        return  # Already seeded (or was modified/cancelled — don't resurrect)

    tomorrow = clock.tomorrow_local(settings).isoformat()
    slot_date = tomorrow
    slot_time = "19:00"
    party_size = 4

    # Allocate a real table for BV-DEMO
    all_tables = conn.execute(
        "SELECT table_id, capacity FROM restaurant_tables ORDER BY table_id"
    ).fetchall()
    free = [(r["table_id"], r["capacity"]) for r in all_tables]
    assigned = allocate(free, party_size)
    if assigned is None:
        raise RuntimeError("Cannot seed BV-DEMO — no tables available (inventory missing?)")

    import datetime
    now_utc = clock.now_utc()
    created_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            INSERT INTO reservations
                (confirmation_code, date, time, party_size, guest_name, phone,
                 phone_normalized, notes, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "BV-DEMO",
                slot_date,
                slot_time,
                party_size,
                "Alex Rivera",
                "555-0123",
                _normalize_phone("555-0123"),
                "",
                "confirmed",
                created_at,
                created_at,
            ),
        )
        for table_id in assigned:
            conn.execute(
                "INSERT INTO reservation_tables (table_id, date, time, confirmation_code) VALUES (?, ?, ?, ?)",
                (table_id, slot_date, slot_time, "BV-DEMO"),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _normalize_phone(phone: str) -> str:
    """Strip all non-digit chars for comparison."""
    return "".join(c for c in phone if c.isdigit())
