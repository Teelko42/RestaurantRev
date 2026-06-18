"""Reset the database to the initial seed state.

Usage:
    .venv/Scripts/python.exe scripts/reset_demo_data.py [--db-path data/reservations.db]
"""
from __future__ import annotations

import argparse
import os
import sys

# Allow running from repo root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.clock import SystemClock
from app.config import Settings
from app.db import connect, init_db, seed_if_empty


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset Bella Vista demo database to initial seed state.")
    parser.add_argument(
        "--db-path",
        default=os.environ.get("BV_DB_PATH", "data/reservations.db"),
        help="Path to SQLite DB file (default: data/reservations.db)",
    )
    args = parser.parse_args()

    db_path = args.db_path

    # Remove existing DB file
    if os.path.exists(db_path):
        os.remove(db_path)
        print(f"Removed existing database: {db_path}")
    else:
        # Ensure the parent directory exists
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

    settings = Settings(db_path=db_path)
    clock = SystemClock()

    conn = connect(db_path)
    try:
        init_db(conn)
        seed_if_empty(conn, clock, settings)
        print(f"Database initialized: {db_path}")
        print("Seeded: 4x2-top, 6x4-top, 2x6-top tables + BV-DEMO reservation")

        # Show what was seeded
        row = conn.execute(
            "SELECT * FROM reservations WHERE confirmation_code = 'BV-DEMO'"
        ).fetchone()
        if row:
            print(
                f"\nBV-DEMO: {row['guest_name']} | party {row['party_size']} | "
                f"{row['date']} {row['time']} | {row['status']}"
            )
            tables = conn.execute(
                "SELECT table_id FROM reservation_tables WHERE confirmation_code = 'BV-DEMO' ORDER BY table_id"
            ).fetchall()
            print(f"  Tables assigned: {[t['table_id'] for t in tables]}")

        table_count = conn.execute("SELECT COUNT(*) as n FROM restaurant_tables").fetchone()["n"]
        print(f"\nTotal tables in inventory: {table_count}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
