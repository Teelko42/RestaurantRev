"""Clock abstraction — inject for tests, use SystemClock for production.

Never call datetime.now() outside this module.
"""
from __future__ import annotations

import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from app.config import Settings


class Clock:
    """Protocol-like base for time abstraction."""

    def now_utc(self) -> datetime.datetime:
        raise NotImplementedError

    def now_local(self, settings: Settings) -> datetime.datetime:
        """Return current time in restaurant local timezone."""
        return self.now_utc().astimezone(settings.tzinfo())

    def today_local(self, settings: Settings) -> datetime.date:
        """Return today's date in restaurant local timezone."""
        return self.now_local(settings).date()

    def tomorrow_local(self, settings: Settings) -> datetime.date:
        """Return tomorrow's date in restaurant local timezone."""
        return self.today_local(settings) + datetime.timedelta(days=1)


class SystemClock(Clock):
    """Real wall-clock time."""

    def now_utc(self) -> datetime.datetime:
        return datetime.datetime.now(tz=datetime.timezone.utc)


class FixedClock(Clock):
    """Deterministic clock for tests. Pass a tz-aware datetime."""

    def __init__(self, fixed_dt: datetime.datetime) -> None:
        if fixed_dt.tzinfo is None:
            raise ValueError("FixedClock requires a tz-aware datetime")
        self._fixed = fixed_dt

    def now_utc(self) -> datetime.datetime:
        return self._fixed.astimezone(datetime.timezone.utc)

    def fixed_dt(self) -> datetime.datetime:
        """Return the stored fixed datetime (as-is, preserving original tz)."""
        return self._fixed
