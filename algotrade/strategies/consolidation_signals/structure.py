"""Confirmed swing pivots on completed candles, without look-ahead.

A candle is a swing high when its high is above the highs of the ``left`` candles before it and not
below those of the ``right`` candles after it (of equal highs the first is the pivot), the same
test as Trend Pullback's ``Swings``. Unlike ``Swings`` the pivots are not forced to alternate: two
swing highs without a swing low between them are both kept, so "the most recent swing high" is
the most recent one, not the higher one. A pivot is known only once its ``right`` candles have
completed: ``confirmed`` is the index of the last of them.

Direction-aware: ``sign`` +1 gives swing highs, -1 swing lows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Swing:
    index: int        # of the pivot candle in the candles given
    price: float      # its high (swing high) or low (swing low)
    confirmed: int    # index of the candle whose completion made it known: index + right
    start: datetime   # the pivot candle
    known_at: datetime  # end of the confirming candle

    def facts(self) -> dict:
        return {"price": self.price, "candle": self.start.isoformat(), "known_at": self.known_at.isoformat()}


def swings(bars: list, left: int, right: int, sign: int) -> list[Swing]:
    """Every pivot of ``bars`` (with high, low, start, end) whose right-hand candles are among them."""
    x = (lambda b: b.high) if sign > 0 else (lambda b: -b.low)
    out = []
    for i in range(left, len(bars) - right):
        v = x(bars[i])
        if all(v > x(b) for b in bars[i - left:i]) and all(v >= x(b) for b in bars[i + 1:i + 1 + right]):
            out.append(Swing(i, bars[i].high if sign > 0 else bars[i].low, i + right, bars[i].start, bars[i + right].end))
    return out


def last_swing(bars: list, left: int, right: int, sign: int) -> Swing | None:
    """The most recent pivot known once the last of ``bars`` had completed."""
    found = swings(bars, left, right, sign)
    return found[-1] if found else None
