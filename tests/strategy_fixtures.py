"""Deterministic synthetic market data for strategy tests (no network)."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from algotrade.clock import IST
from algotrade.marketdata.candles import resample
from algotrade.models import Candle


def trading_days(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return sorted(out)


def minute_candles(token: int, days: list[date], start_price: float = 1000.0, drift: float = 0.02,
                   vol: float = 0.4, seed: int = 7, last_until: datetime | None = None) -> list[Candle]:
    """Random-walk 1-minute candles with an upward drift for full sessions."""
    rnd = random.Random(seed)
    px = start_price
    out = []
    for d in days:
        t = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        end = datetime(d.year, d.month, d.day, 15, 30, tzinfo=IST)
        while t < end and (last_until is None or t < last_until):
            o = px
            c = max(1.0, o + rnd.gauss(drift, vol))
            h = max(o, c) + abs(rnd.gauss(0, vol / 3))
            l = min(o, c) - abs(rnd.gauss(0, vol / 3))
            out.append(Candle(token, 1, t, round(o, 2), round(h, 2), round(l, 2), round(c, 2),
                              rnd.randint(2000, 9000), True))
            px = c
            t += timedelta(minutes=1)
    return out


def by_timeframe(minutes: list[Candle], tfs=(2, 5, 15)) -> dict[int, list[Candle]]:
    out = {1: minutes}
    for tf in tfs:
        out[tf] = [c for c in resample(minutes, tf) if c.complete]
    return out
