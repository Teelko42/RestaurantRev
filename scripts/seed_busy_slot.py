"""Seed a busy slot by filling it with reservations (for demoing US-2 alternatives).

Usage:
    .venv/Scripts/python.exe scripts/seed_busy_slot.py [--date YYYY-MM-DD] [--time HH:MM] [--db-path ...]
"""
from __future__ import annotations

import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.clock import SystemClock
from app.config import Settings
from app.db import connect, init_db, seed_if_empty
from app.reservation_service import ReservationService
from app.schemas import DomainError, UnavailableError


# Dummy guest pool for seeding
_GUESTS = [
    ("Fiona Green", "555-1001"),
    ("Marco Rossi", "555-1002"),
    ("Priya Patel", "555-1003"),
    ("James Kim", "555-1004"),
    ("Sofia Torres", "555-1005"),
    ("Liam Chen", "555-1006"),
    ("Amara Nwosu", "555-1007"),
    ("Ethan Walsh", "555-1008"),
    ("Mia Johansson", "555-1009"),
    ("Oscar Reyes", "555-1010"),
    ("Nina Larsson", "555-1011"),
    ("Ben Okafor", "555-1012"),
]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fill a time slot with reservations to trigger the alternatives flow."
    )
    parser.add_argument(
        "--db-path",
        default=os.environ.get("BV_DB_PATH", "data/reservations.db"),
        help="Path to SQLite DB (default: data/reservations.db)",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Date to fill (YYYY-MM-DD). Defaults to tomorrow.",
    )
    parser.add_argument(
        "--time",
        default="19:00",
        help="Slot time to fill (HH:MM). Default: 19:00",
    )
    parser.add_argument(
        "--party-size",
        type=int,
        default=2,
        help="Party size for each booking (default: 2). Smaller = fill slot faster.",
    )
    args = parser.parse_args()

    settings = Settings(db_path=args.db_path)
    clock = SystemClock()

    # Ensure DB is initialized
    conn = connect(args.db_path)
    try:
        init_db(conn)
        seed_if_empty(conn, clock, settings)
    finally:
        conn.close()

    # Compute date
    if args.date:
        target_date = args.date
    else:
        tz = settings.tzinfo()
        tomorrow = (datetime.datetime.now(tz=tz) + datetime.timedelta(days=1)).date()
        target_date = tomorrow.isoformat()

    target_time = args.time
    party_size = args.party_size

    print(f"Filling slot {target_date} {target_time} with party_size={party_size}...")
    print()

    service = ReservationService(settings, clock)
    booked = 0

    for name, phone in _GUESTS:
        try:
            rsv = service.create_reservation(
                date=target_date,
                time=target_time,
                party_size=party_size,
                guest_name=name,
                phone=phone,
                notes="demo booking",
            )
            print(f"  Booked {rsv.confirmation_code}: {name} (party {party_size})")
            booked += 1
        except UnavailableError:
            print(f"  Slot is now FULL after {booked} bookings.")
            break
        except DomainError as exc:
            print(f"  Skipping {name}: {exc.message}")

    print()
    print(f"Done. Booked {booked} reservations for {target_date} {target_time}.")
    print("Check availability for this slot to see alternatives offered.")


if __name__ == "__main__":
    main()
