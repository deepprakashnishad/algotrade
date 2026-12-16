"""Tick -> candle aggregation with explicit forming/completed state and gap detection.

Buckets are anchored to the session open (09:15 IST), the same way Kite's
historical API aligns intraday candles, so live and preloaded candles line up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from ..clock import at
from ..models import Candle, Tick


@dataclass
class GapEvent:
    token: int
    timeframe: int
    missing_starts: list[datetime]


@dataclass
class BuildResult:
    completed: list[Candle] = field(default_factory=list)
    gaps: list[GapEvent] = field(default_factory=list)


def bucket_start(ts: datetime, timeframe: int, session_open: time, session_close: time) -> datetime | None:
    """Start of the candle containing ``ts``; None outside the session."""
    day_open = at(ts.date(), session_open.strftime("%H:%M"))
    day_close = at(ts.date(), session_close.strftime("%H:%M"))
    if ts < day_open or ts >= day_close:
        return None
    minutes = int((ts - day_open).total_seconds() // 60)
    return day_open + timedelta(minutes=(minutes // timeframe) * timeframe)


class CandleBuilder:
    def __init__(
        self,
        token: int,
        timeframe: int,
        session_open: time = time(9, 15),
        session_close: time = time(15, 30),
        close_grace_s: float = 1.0,
    ):
        self.token = token
        self.tf = timeframe
        self.session_open = session_open
        self.session_close = session_close
        self.close_grace = timedelta(seconds=close_grace_s)
        self.forming: Candle | None = None
        self.last_completed_start: datetime | None = None
        self._last_cum_volume: int | None = None
        self.late_ticks = 0

    def _end(self, start: datetime) -> datetime:
        end = start + timedelta(minutes=self.tf)
        close = at(start.date(), self.session_close.strftime("%H:%M"))
        return min(end, close)

    def seed(self, last_completed: Candle) -> None:
        """Continue from preloaded history so gaps against history are detected."""
        self.last_completed_start = last_completed.start

    def on_tick(self, tick: Tick) -> BuildResult:
        res = BuildResult()
        b = bucket_start(tick.exchange_ts, self.tf, self.session_open, self.session_close)
        vol_delta = 0
        if tick.volume is not None:
            if self._last_cum_volume is not None and tick.volume >= self._last_cum_volume:
                vol_delta = tick.volume - self._last_cum_volume
            self._last_cum_volume = tick.volume
        if b is None:
            return res
        if self.forming is not None and b < self.forming.start:
            self.late_ticks += 1
            return res
        if self.forming is None and self.last_completed_start is not None and b <= self.last_completed_start:
            self.late_ticks += 1  # bucket already closed by the timer or history
            return res
        if self.forming is not None and b > self.forming.start:
            res.completed.append(self._complete())
        if self.forming is None:
            self._check_gap(b, res)
            self.forming = Candle(self.token, self.tf, b, tick.ltp, tick.ltp, tick.ltp, tick.ltp, vol_delta, False, 1)
            return res
        c = self.forming
        c.high = max(c.high, tick.ltp)
        c.low = min(c.low, tick.ltp)
        c.close = tick.ltp
        c.volume += vol_delta
        c.ticks += 1
        return res

    def close_due(self, now: datetime) -> BuildResult:
        """Complete the forming candle once its period (plus grace) has passed,
        even if no further tick arrives (quiet instruments, end of session)."""
        res = BuildResult()
        if self.forming is not None and now >= self._end(self.forming.start) + self.close_grace:
            res.completed.append(self._complete())
        return res

    def _complete(self) -> Candle:
        c = self.forming
        assert c is not None
        c.complete = True
        self.last_completed_start = c.start
        self.forming = None
        return c

    def _check_gap(self, new_start: datetime, res: BuildResult) -> None:
        last = self.last_completed_start
        if last is None or last.date() != new_start.date():
            return
        expected = last + timedelta(minutes=self.tf)
        missing = []
        while expected < new_start:
            missing.append(expected)
            expected += timedelta(minutes=self.tf)
        if missing:
            res.gaps.append(GapEvent(self.token, self.tf, missing))


def resample(candles: list[Candle], timeframe: int, session_open: time = time(9, 15),
             session_close: time = time(15, 30)) -> list[Candle]:
    """Aggregate completed lower-timeframe candles (e.g. 1-minute) into ``timeframe``.

    Kite's historical API has no 2-minute interval, so 2-minute history is built
    from 1-minute candles. A bucket is only marked complete if its last
    sub-candle ends at the bucket end; callers drop incomplete tails.
    """
    out: list[Candle] = []
    cur: Candle | None = None
    for c in sorted(candles, key=lambda x: x.start):
        b = bucket_start(c.start, timeframe, session_open, session_close)
        if b is None:
            continue
        if cur is None or cur.start != b:
            if cur is not None:
                out.append(cur)
            cur = Candle(c.token, timeframe, b, c.open, c.high, c.low, c.close, c.volume, False, c.ticks)
        else:
            cur.high = max(cur.high, c.high)
            cur.low = min(cur.low, c.low)
            cur.close = c.close
            cur.volume += c.volume
            cur.ticks += c.ticks
        bucket_end = min(b + timedelta(minutes=timeframe), at(b.date(), session_close.strftime("%H:%M")))
        cur.complete = c.complete and c.end >= bucket_end
    if cur is not None:
        out.append(cur)
    return out
