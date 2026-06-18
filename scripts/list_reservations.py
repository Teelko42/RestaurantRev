"""List reservations with assigned tables in a readable format.

Usage:
    .venv/Scripts/python.exe scripts/list_reservations.py [--date YYYY-MM-DD] [--db-path ...]
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Settings
from app.db import connect
from app.repository import get_tables_for_reservation, list_reservations_for_date


def main() -> None:
    parser = argparse.ArgumentParser(description="List Bella Vista reservations.")
    parser.add_argument(
        "--db-path",
        default=os.environ.get("BV_DB_PATH", "data/reservations.db"),
        help="Path to SQLite DB (default: data/reservations.db)",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Filter by date YYYY-MM-DD. Omit for all reservations.",
    )
    args = parser.parse_args()

    db_path = args.db_path
    if not os.path.exists(db_path):
        print(f"Database not found: {db_path}")
        print("Run scripts/reset_demo_data.py first.")
        sys.exit(1)

    conn = connect(db_path)
    try:
        rows = list_reservations_for_date(conn, args.date)

        if not rows:
            print("No reservations found.")
            return

        header = f"{'Code':<12} {'Date':<12} {'Time':<8} {'Party':>5}  {'Guest':<22} {'Phone':<14} {'Status':<12} {'Tables'}"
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
        total = len(rows)
        print(f"Total: {total} reservation(s)")

        # Show table inventory summary
        inv = conn.execute(
            "SELECT capacity, COUNT(*) as n FROM restaurant_tables GROUP BY capacity ORDER BY capacity"
        ).fetchall()
        if inv:
            print("\nTable inventory:")
            for r in inv:
                print(f"  {r['n']}x {r['capacity']}-top")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
