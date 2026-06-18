"""Admin CLI for Bella Vista Restaurant — staff-only, never wired into guest chat.

Subcommands:
  list     --date YYYY-MM-DD          list reservations + assigned tables
  block    --date --time [--reason]   block a slot (prevents new bookings)
  unblock  --date --time              remove a block
  blocks                              list all active blocks
  waitlist [--date YYYY-MM-DD]        list waitlist entries

Usage:
  .venv/Scripts/python.exe scripts/admin.py list --date 2026-06-17
  .venv/Scripts/python.exe scripts/admin.py block --date 2026-06-18 --time 19:00 --reason "private event"
  .venv/Scripts/python.exe scripts/admin.py unblock --date 2026-06-18 --time 19:00
  .venv/Scripts/python.exe scripts/admin.py blocks
  .venv/Scripts/python.exe scripts/admin.py waitlist
  .venv/Scripts/python.exe scripts/admin.py waitlist --date 2026-06-18

Pass --db-path or set BV_DB_PATH to point at a different database.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import datetime
from zoneinfo import ZoneInfo

from app.clock import FixedClock
from app.config import Settings
from app.db import connect, init_db
from app.repository import (
    get_tables_for_reservation,
    list_blocked,
    list_reservations_for_date,
    list_waitlist,
)
from app.reservation_service import ReservationService
from app.schemas import ValidationError


def _get_service(db_path: str) -> ReservationService:
    """Build a ReservationService against the given DB, using a live clock."""
    # Use a real wall-clock via a minimal wrapper (not FixedClock)
    import datetime as _dt

    class _LiveClock:
        def now_utc(self) -> _dt.datetime:
            return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)

        def now_local(self, settings: Settings) -> _dt.datetime:
            tz = ZoneInfo(settings.timezone)
            return _dt.datetime.now(tz)

        def today_local(self, settings: Settings) -> _dt.date:
            return self.now_local(settings).date()

        def tomorrow_local(self, settings: Settings) -> _dt.date:
            return self.today_local(settings) + _dt.timedelta(days=1)

    settings = Settings(db_path=db_path, timezone="America/Chicago")

    # Ensure schema exists (idempotent)
    conn = connect(db_path)
    try:
        init_db(conn)
    finally:
        conn.close()

    return ReservationService(settings, _LiveClock())


# ---------------------------------------------------------------------------
# Subcommand: list
# ---------------------------------------------------------------------------

def cmd_list(args: argparse.Namespace) -> None:
    """List reservations for a given date (or all dates)."""
    db_path = args.db_path
    if not os.path.exists(db_path):
        print(f"Database not found: {db_path}")
        sys.exit(1)

    conn = connect(db_path)
    try:
        rows = list_reservations_for_date(conn, args.date)

        if not rows:
            msg = f"No reservations found"
            if args.date:
                msg += f" for {args.date}"
            print(msg + ".")
            return

        header = (
            f"{'Code':<12} {'Date':<12} {'Time':<8} {'Party':>5}  "
            f"{'Guest':<22} {'Phone':<14} {'Status':<12} {'Tables'}"
        )
        print(header)
        print("-" * len(header))

        for row in rows:
            tables = get_tables_for_reservation(conn, row["confirmation_code"])
            tables_str = ", ".join(tables) if tables else "(none)"
            notes_preview = (row["notes"] or "")[:20]
            if len(row["notes"] or "") > 20:
                notes_preview += "..."
            print(
                f"{row['confirmation_code']:<12} "
                f"{row['date']:<12} "
                f"{row['time']:<8} "
                f"{row['party_size']:>5}  "
                f"{row['guest_name']:<22} "
                f"{row['phone']:<14} "
                f"{row['status']:<12} "
                f"{tables_str}"
                + (f"  notes: {notes_preview!r}" if notes_preview else "")
            )

        print()
        print(f"Total: {len(rows)} reservation(s)")

    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Subcommand: block
# ---------------------------------------------------------------------------

def cmd_block(args: argparse.Namespace) -> None:
    """Block a slot so it is unavailable for new bookings."""
    svc = _get_service(args.db_path)
    reason = args.reason or ""
    try:
        svc.block_slot(args.date, args.time, reason)
        reason_note = f" (reason: {reason!r})" if reason else ""
        print(f"Blocked: {args.date} {args.time}{reason_note}")
    except ValidationError as exc:
        print(f"Error: {exc.message}")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Subcommand: unblock
# ---------------------------------------------------------------------------

def cmd_unblock(args: argparse.Namespace) -> None:
    """Remove a block from a slot."""
    db_path = args.db_path
    conn = connect(db_path)
    try:
        init_db(conn)
        from app.repository import unblock_slot
        conn.execute("BEGIN IMMEDIATE")
        try:
            unblock_slot(conn, args.date, args.time)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        print(f"Unblocked: {args.date} {args.time}")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Subcommand: blocks
# ---------------------------------------------------------------------------

def cmd_blocks(args: argparse.Namespace) -> None:
    """List all currently blocked slots."""
    db_path = args.db_path
    conn = connect(db_path)
    try:
        init_db(conn)
        rows = list_blocked(conn)
        if not rows:
            print("No blocked slots.")
            return

        header = f"{'Date':<14} {'Time':<10} {'Blocked At':<22} {'Reason'}"
        print(header)
        print("-" * 60)
        for row in rows:
            print(
                f"{row['date']:<14} "
                f"{row['time']:<10} "
                f"{row['created_at']:<22} "
                f"{row['reason'] or ''}"
            )
        print(f"\nTotal: {len(rows)} blocked slot(s)")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Subcommand: waitlist
# ---------------------------------------------------------------------------

def cmd_waitlist(args: argparse.Namespace) -> None:
    """List waitlist entries, optionally filtered by date."""
    db_path = args.db_path
    conn = connect(db_path)
    try:
        init_db(conn)
        rows = list_waitlist(conn, args.date if hasattr(args, "date") else None)
        if not rows:
            msg = "No waitlist entries"
            date_val = getattr(args, "date", None)
            if date_val:
                msg += f" for {date_val}"
            print(msg + ".")
            return

        header = (
            f"{'ID':>5} {'Date':<12} {'Time':<8} {'Party':>5}  "
            f"{'Guest':<22} {'Phone':<16} {'Status':<10} {'Added At'}"
        )
        print(header)
        print("-" * len(header))
        for row in rows:
            print(
                f"{row['id']:>5} "
                f"{row['date']:<12} "
                f"{row['time']:<8} "
                f"{row['party_size']:>5}  "
                f"{row['guest_name']:<22} "
                f"{row['phone']:<16} "
                f"{row['status']:<10} "
                f"{row['created_at']}"
            )
        print(f"\nTotal: {len(rows)} waitlist entr{'y' if len(rows) == 1 else 'ies'}")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    default_db = os.environ.get("BV_DB_PATH", "data/reservations.db")

    parser = argparse.ArgumentParser(
        prog="admin.py",
        description="Bella Vista Admin CLI — staff only, never wired into guest chat.",
    )
    parser.add_argument(
        "--db-path",
        default=default_db,
        help=f"Path to SQLite DB (default: {default_db} or BV_DB_PATH env var)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = sub.add_parser("list", help="List reservations for a date.")
    p_list.add_argument("--date", default=None, help="YYYY-MM-DD (omit for all)")
    p_list.set_defaults(func=cmd_list)

    # block
    p_block = sub.add_parser("block", help="Block a slot (prevents new bookings).")
    p_block.add_argument("--date", required=True, help="YYYY-MM-DD")
    p_block.add_argument("--time", required=True, help="HH:MM (24h)")
    p_block.add_argument("--reason", default="", help="Optional reason text")
    p_block.set_defaults(func=cmd_block)

    # unblock
    p_unblock = sub.add_parser("unblock", help="Remove a slot block.")
    p_unblock.add_argument("--date", required=True, help="YYYY-MM-DD")
    p_unblock.add_argument("--time", required=True, help="HH:MM (24h)")
    p_unblock.set_defaults(func=cmd_unblock)

    # blocks
    p_blocks = sub.add_parser("blocks", help="List all active blocks.")
    p_blocks.set_defaults(func=cmd_blocks)

    # waitlist
    p_waitlist = sub.add_parser("waitlist", help="List waitlist entries.")
    p_waitlist.add_argument("--date", default=None, help="YYYY-MM-DD (omit for all)")
    p_waitlist.set_defaults(func=cmd_waitlist)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
