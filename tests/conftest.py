"""Shared pytest fixtures for Bella Vista Reservation Agent tests.

FixedClock instant chosen:
  2026-06-16T20:00:00-05:00 (America/Chicago)  →  2026-06-17T01:00:00Z UTC
  This is a Tuesday 20:00 local, so:
    - today_local  = 2026-06-16 (Tuesday — open day)
    - tomorrow_local = 2026-06-17 (Wednesday — open day, valid for BV-DEMO)
  The time 20:00 local means slots <= 20:00 on the same day are in the past,
  but slots at 20:30 and later on Tuesday 2026-06-16 are still bookable.
  All tests that need an open "tomorrow" use 2026-06-17 (Wednesday).
"""
from __future__ import annotations

import datetime
import os
import sys
from typing import Optional

import pytest
from zoneinfo import ZoneInfo

# Make sure repo root is on path when running from tests/
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.clock import FixedClock
from app.config import Settings
from app.db import connect, init_db, seed_if_empty
from app.reservation_service import ReservationService
from app.tools import Tools, build_tools

# ---------------------------------------------------------------------------
# The fixed instant (document this in RESULT.md)
# ---------------------------------------------------------------------------
# Local: Tuesday 2026-06-16 20:00:00 America/Chicago
# UTC:   2026-06-17 01:00:00Z
_FIXED_LOCAL_DT = datetime.datetime(
    2026, 6, 16, 20, 0, 0,
    tzinfo=ZoneInfo("America/Chicago"),
)


@pytest.fixture
def fixed_clock() -> FixedClock:
    """A FixedClock at Tuesday 2026-06-16 20:00:00 America/Chicago."""
    return FixedClock(_FIXED_LOCAL_DT)


@pytest.fixture
def settings(tmp_path) -> Settings:
    """Settings pointing at a fresh temp SQLite database."""
    db_path = str(tmp_path / "test_reservations.db")
    return Settings(db_path=db_path, timezone="America/Chicago")


@pytest.fixture
def seeded_db(settings, fixed_clock):
    """Open connection to a fully initialized + seeded temp DB. Caller must close."""
    conn = connect(settings.db_path)
    init_db(conn)
    seed_if_empty(conn, fixed_clock, settings)
    yield conn
    conn.close()


@pytest.fixture
def service(settings, fixed_clock) -> ReservationService:
    """ReservationService backed by fresh temp DB (initialized + seeded)."""
    conn = connect(settings.db_path)
    try:
        init_db(conn)
        seed_if_empty(conn, fixed_clock, settings)
    finally:
        conn.close()
    return ReservationService(settings, fixed_clock)


@pytest.fixture
def tools(settings, fixed_clock) -> Tools:
    """Tools backed by fresh temp DB (initialized + seeded)."""
    return build_tools(settings, fixed_clock)


# ---------------------------------------------------------------------------
# Helper constants for tests
# ---------------------------------------------------------------------------

# tomorrow in restaurant-local time (from the fixed clock)
TOMORROW = "2026-06-17"  # Wednesday
TODAY = "2026-06-16"     # Tuesday
DAY_AFTER = "2026-06-18" # Thursday
