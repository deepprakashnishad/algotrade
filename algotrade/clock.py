"""Time helpers. All wall-clock times are IST (India has no DST, so a fixed offset is exact).

Every component takes a ``Clock`` so tests can drive time deterministically.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


class Clock(Protocol):
    def now(self) -> datetime:
        """Current wall-clock time, timezone-aware IST."""

    def monotonic_ns(self) -> int:
        """Monotonic nanoseconds, for latency and staleness measurement."""


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(IST)

    def monotonic_ns(self) -> int:
        return time.monotonic_ns()


class FakeClock:
    """Manually advanced clock for tests and replay."""

    def __init__(self, start: datetime):
        if start.tzinfo is None:
            start = start.replace(tzinfo=IST)
        self._now = start
        self._mono = 1_000_000_000

    def now(self) -> datetime:
        return self._now

    def monotonic_ns(self) -> int:
        return self._mono

    def advance(self, seconds: float = 0, **kw) -> datetime:
        delta = timedelta(seconds=seconds, **kw)
        self._now += delta
        self._mono += int(delta.total_seconds() * 1e9)
        return self._now

    def set(self, when: datetime) -> None:
        if when.tzinfo is None:
            when = when.replace(tzinfo=IST)
        if when < self._now:
            raise ValueError("FakeClock cannot go backwards")
        self.advance((when - self._now).total_seconds())


def to_ist(dt: datetime) -> datetime:
    """Kite returns naive datetimes that are already IST; make them aware."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def at(day: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":")[:2])
    s = int(hhmm.split(":")[2]) if hhmm.count(":") == 2 else 0
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=IST)
