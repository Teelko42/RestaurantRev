"""Persistence queries — parameterized SQL only, no business logic.

All functions accept an open sqlite3.Connection. The caller controls
transactions (BEGIN IMMEDIATE / COMMIT / ROLLBACK).
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def list_all_tables(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    """Return all restaurant tables ordered by table_id."""
    return conn.execute(
        "SELECT table_id, capacity FROM restaurant_tables ORDER BY table_id"
    ).fetchall()


def free_tables_for_slot(
    conn: sqlite3.Connection,
    date: str,
    time: str,
    exclude_code: Optional[str] = None,
) -> List[Tuple[str, int]]:
    """Return (table_id, capacity) for tables not assigned to any confirmed reservation
    in the given slot, except those held by `exclude_code` (which are treated as free).

    exclude_code semantics (from CONTRACTS.md):
      None   → all confirmed reservations' tables count as taken.
      A code → that reservation's currently-held tables are treated as FREE.
               If the code is unknown/cancelled, behaves like None (no rows excluded).
    """
    if exclude_code is not None:
        rows = conn.execute(
            """
            SELECT t.table_id, t.capacity
            FROM restaurant_tables t
            LEFT JOIN reservation_tables rt2
                ON  rt2.table_id = t.table_id
                AND rt2.date = ?
                AND rt2.time = ?
                AND rt2.confirmation_code != ?
            WHERE rt2.table_id IS NULL
            ORDER BY t.table_id
            """,
            (date, time, exclude_code),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT t.table_id, t.capacity
            FROM restaurant_tables t
            LEFT JOIN reservation_tables rt
                ON  rt.table_id = t.table_id
                AND rt.date = ?
                AND rt.time = ?
            WHERE rt.table_id IS NULL
            ORDER BY t.table_id
            """,
            (date, time),
        ).fetchall()
    return [(r["table_id"], r["capacity"]) for r in rows]


# ---------------------------------------------------------------------------
# Reservations
# ---------------------------------------------------------------------------

def get_reservation_by_code(
    conn: sqlite3.Connection,
    code: str,
) -> Optional[sqlite3.Row]:
    """Look up a reservation by confirmation_code (case-insensitive)."""
    return conn.execute(
        "SELECT * FROM reservations WHERE UPPER(confirmation_code) = UPPER(?)",
        (code,),
    ).fetchone()


def find_by_name_and_date(
    conn: sqlite3.Connection,
    guest_name: str,
    date: str,
) -> List[sqlite3.Row]:
    """Find confirmed reservations by (guest_name, date). May return 0, 1, or many."""
    return conn.execute(
        """
        SELECT * FROM reservations
        WHERE LOWER(guest_name) = LOWER(?)
          AND date = ?
          AND status = 'confirmed'
        """,
        (guest_name, date),
    ).fetchall()


def confirmed_exists_for_phone_date(
    conn: sqlite3.Connection,
    phone_normalized: str,
    date: str,
    exclude_code: Optional[str] = None,
) -> bool:
    """Return True if any confirmed reservation exists for (phone_normalized, date).

    exclude_code: if provided, skip that specific reservation (for modify).
    """
    if exclude_code is not None:
        row = conn.execute(
            """
            SELECT 1 FROM reservations
            WHERE phone_normalized = ?
              AND date = ?
              AND status = 'confirmed'
              AND confirmation_code != ?
            LIMIT 1
            """,
            (phone_normalized, date, exclude_code),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT 1 FROM reservations
            WHERE phone_normalized = ?
              AND date = ?
              AND status = 'confirmed'
            LIMIT 1
            """,
            (phone_normalized, date),
        ).fetchone()
    return row is not None


def insert_reservation(
    conn: sqlite3.Connection,
    confirmation_code: str,
    date: str,
    time: str,
    party_size: int,
    guest_name: str,
    phone: str,
    phone_normalized: str,
    notes: str,
    status: str,
    created_at: str,
    updated_at: str,
) -> None:
    """Insert a new reservation row."""
    conn.execute(
        """
        INSERT INTO reservations
            (confirmation_code, date, time, party_size, guest_name, phone,
             phone_normalized, notes, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            confirmation_code,
            date,
            time,
            party_size,
            guest_name,
            phone,
            phone_normalized,
            notes,
            status,
            created_at,
            updated_at,
        ),
    )


def assign_tables(
    conn: sqlite3.Connection,
    table_ids: List[str],
    date: str,
    time: str,
    confirmation_code: str,
) -> None:
    """Insert rows into reservation_tables for each table_id."""
    for table_id in table_ids:
        conn.execute(
            "INSERT INTO reservation_tables (table_id, date, time, confirmation_code) VALUES (?, ?, ?, ?)",
            (table_id, date, time, confirmation_code),
        )


def release_tables(conn: sqlite3.Connection, confirmation_code: str) -> None:
    """Delete all reservation_tables rows for a reservation code."""
    conn.execute(
        "DELETE FROM reservation_tables WHERE confirmation_code = ?",
        (confirmation_code,),
    )


def set_status(
    conn: sqlite3.Connection,
    confirmation_code: str,
    status: str,
    updated_at: str,
) -> None:
    """Update reservation status."""
    conn.execute(
        "UPDATE reservations SET status = ?, updated_at = ? WHERE confirmation_code = ?",
        (status, updated_at, confirmation_code),
    )


def update_reservation_fields(
    conn: sqlite3.Connection,
    confirmation_code: str,
    fields: Dict[str, Any],
    updated_at: str,
) -> None:
    """Update a subset of reservation fields.

    `fields` should only contain keys that are valid column names.
    updated_at is always updated.
    """
    if not fields:
        return
    set_clauses = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values())
    values.append(updated_at)
    values.append(confirmation_code)
    conn.execute(
        f"UPDATE reservations SET {set_clauses}, updated_at = ? WHERE confirmation_code = ?",
        values,
    )


def count_reservations(conn: sqlite3.Connection) -> int:
    """Return total number of reservation rows."""
    row = conn.execute("SELECT COUNT(*) as n FROM reservations").fetchone()
    return row["n"] if row else 0


def count_confirmed_for_slot(conn: sqlite3.Connection, date: str, time: str) -> int:
    """Return number of confirmed reservations for a given slot."""
    row = conn.execute(
        "SELECT COUNT(*) as n FROM reservations WHERE date=? AND time=? AND status='confirmed'",
        (date, time),
    ).fetchone()
    return row["n"] if row else 0


def list_reservations_for_date(
    conn: sqlite3.Connection,
    date: Optional[str] = None,
) -> List[sqlite3.Row]:
    """List reservations, optionally filtered by date, ordered by date/time."""
    if date:
        return conn.execute(
            "SELECT * FROM reservations WHERE date = ? ORDER BY time, confirmation_code",
            (date,),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM reservations ORDER BY date, time, confirmation_code"
    ).fetchall()


def get_tables_for_reservation(
    conn: sqlite3.Connection,
    confirmation_code: str,
) -> List[str]:
    """Return table_ids assigned to a reservation."""
    rows = conn.execute(
        "SELECT table_id FROM reservation_tables WHERE confirmation_code = ? ORDER BY table_id",
        (confirmation_code,),
    ).fetchall()
    return [r["table_id"] for r in rows]


# ---------------------------------------------------------------------------
# Blocked slots
# ---------------------------------------------------------------------------

def is_slot_blocked(conn: sqlite3.Connection, date: str, time: str) -> bool:
    """Return True if the given (date, time) slot is in blocked_slots."""
    row = conn.execute(
        "SELECT 1 FROM blocked_slots WHERE date = ? AND time = ?",
        (date, time),
    ).fetchone()
    return row is not None


def block_slot(
    conn: sqlite3.Connection,
    date: str,
    time: str,
    reason: str,
    created_at: str,
) -> None:
    """Insert or replace a blocked_slots row. Caller manages transaction."""
    conn.execute(
        "INSERT OR REPLACE INTO blocked_slots (date, time, reason, created_at) VALUES (?, ?, ?, ?)",
        (date, time, reason, created_at),
    )


def unblock_slot(conn: sqlite3.Connection, date: str, time: str) -> None:
    """Remove a blocked_slots row. No-op if not blocked. Caller manages transaction."""
    conn.execute(
        "DELETE FROM blocked_slots WHERE date = ? AND time = ?",
        (date, time),
    )


def list_blocked(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    """Return all blocked_slots rows ordered by date, time."""
    return conn.execute(
        "SELECT date, time, reason, created_at FROM blocked_slots ORDER BY date, time"
    ).fetchall()


# ---------------------------------------------------------------------------
# Waitlist
# ---------------------------------------------------------------------------

def add_waitlist_entry(
    conn: sqlite3.Connection,
    date: str,
    time: str,
    party_size: int,
    guest_name: str,
    phone: str,
    phone_normalized: str,
    created_at: str,
) -> int:
    """Insert a waitlist row and return the new row id. Caller manages transaction."""
    cursor = conn.execute(
        """
        INSERT INTO waitlist
            (date, time, party_size, guest_name, phone, phone_normalized, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'waiting', ?)
        """,
        (date, time, party_size, guest_name, phone, phone_normalized, created_at),
    )
    return cursor.lastrowid


def list_waitlist(
    conn: sqlite3.Connection,
    date: Optional[str] = None,
) -> List[sqlite3.Row]:
    """Return waitlist rows, optionally filtered by date, ordered by created_at."""
    if date:
        return conn.execute(
            "SELECT * FROM waitlist WHERE date = ? ORDER BY created_at, id",
            (date,),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM waitlist ORDER BY date, time, created_at, id"
    ).fetchall()
