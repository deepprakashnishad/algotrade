"""Price structure from completed candles: confirmed swing highs and lows, the impulse on
the middle timeframe, and the end of a pullback on the entry timeframe.

A pivot is known only once the candles to its right have completed, and ``confirmed`` says
when that was. Everything here works for both directions: for a short, ``sign`` is -1 and
"swing high" and "swing low" trade places.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime

HIGH, LOW = "HIGH", "LOW"


@dataclass(frozen=True)
class Pivot:
    kind: str  # HIGH or LOW
    price: float
    start: datetime  # the candle that made it
    end: datetime
    confirmed: datetime  # when it became known
    label: str = ""  # HH, LH, EH, HL, LL or EL; empty for the first of its kind

    def facts(self) -> dict:
        return {"kind": self.kind, "price": self.price, "at": self.start.isoformat(),
                "confirmed": self.confirmed.isoformat(), "label": self.label}


class Swings:
    """Alternating swing highs and lows.

    - A high must be above the ``left`` candles before it and not below the ``right`` ones
      after it, so of several equal highs the first is the pivot. Lows likewise.
    - Two highs without a low between them: the higher one stays, the earlier if equal.
    - A low that isn't below the high before it is no swing and is ignored.
    - A candle that is both: first the kind that continues the alternation. Without a
      pivot before it, a rising candle made its low first.
    - Equal to the previous pivot of its kind is neither higher nor lower: EH or EL.

    ``strict``: a pivot must also be beyond the candles to its right, so equal ones are none,
    and a candle that is both a high and a low is ignored.
    """

    def __init__(self, left: int = 2, right: int = 2, keep: int = 60, strict: bool = False):
        self.left, self.right, self.keep, self.strict = left, right, keep, strict
        self._bars: deque = deque(maxlen=left + right + 1)
        self.pivots: list[Pivot] = []

    def update(self, bar) -> list[Pivot]:
        """``bar`` has start, end, open, high, low, close. Returns newly confirmed pivots."""
        self._bars.append(bar)
        if len(self._bars) < self.left + self.right + 1:
            return []
        bars = list(self._bars)
        c, before, after = bars[self.left], bars[:self.left], bars[self.left + 1:]
        found = []
        if all(c.high > b.high for b in before) and all(c.high >= b.high for b in after):
            found.append((HIGH, c.high))
        if all(c.low < b.low for b in before) and all(c.low <= b.low for b in after):
            found.append((LOW, c.low))
        if self.strict:
            found = [(kind, x) for kind, x in found if all(x != (b.high if kind == HIGH else b.low) for b in after)] if len(found) == 1 else []
        if len(found) == 2:
            low_first = self.pivots[-1].kind == HIGH if self.pivots else c.close >= c.open
            found.sort(key=lambda f: (f[0] == LOW) != low_first)
        return [p for kind, price in found if (p := self._add(kind, price, c, bar.end))]

    def _add(self, kind: str, price: float, c, confirmed: datetime) -> Pivot | None:
        sign = 1 if kind == HIGH else -1
        last = self.pivots[-1] if self.pivots else None
        if last and last.kind == kind:
            if (price - last.price) * sign <= 0:
                return None
            self.pivots.pop()
        elif last and (price - last.price) * sign <= 0:
            return None
        same = next((p for p in reversed(self.pivots) if p.kind == kind), None)
        label = "" if same is None else ("H" if price > same.price else "L" if price < same.price else "E") + kind[0]
        p = Pivot(kind, price, c.start, c.end, confirmed, label)
        self.pivots.append(p)
        del self.pivots[:-self.keep]
        return p


@dataclass(frozen=True)
class Impulse:
    start: Pivot
    end: Pivot

    @property
    def range(self) -> float:
        return abs(self.end.price - self.start.price)

    def depth(self, worst: float) -> float:
        """How much of the impulse was given back at ``worst``."""
        sign = 1 if self.end.kind == HIGH else -1
        return (self.end.price - worst) * sign / self.range


def last_impulse(pivots: list[Pivot], sign: int) -> Impulse | None:
    """Long: the last swing high and the swing low it came from, which must be a higher low.
    Short: the last swing low and the lower high it came from."""
    kind, origin = (HIGH, "HL") if sign > 0 else (LOW, "LH")
    for i in range(len(pivots) - 1, 0, -1):
        if pivots[i].kind == kind:
            a, b = pivots[i - 1], pivots[i]
            return Impulse(a, b) if a.label == origin and b.start > a.start else None
    return None


@dataclass(frozen=True)
class Turn:
    """Long: pullback low, the swing high after it, and the higher low after that."""

    extreme: Pivot
    level: Pivot  # a close beyond it confirms the turn
    hold: Pivot  # the stop goes behind it

    def facts(self) -> dict:
        return {"pullback_extreme": self.extreme.facts(), "broken_level": self.level.facts(),
                "stop_level": self.hold.facts()}


def find_turn(pivots: list[Pivot], sign: int, since: datetime, worst: float) -> Turn | None:
    """The turn in direction ``sign`` after ``since``, whose extreme is ``worst``, the furthest
    price since then. With several swings after the extreme, the level is the furthest one
    that has a swing behind it, and the stop goes behind the latest of those."""
    against, with_it = (LOW, HIGH) if sign > 0 else (HIGH, LOW)
    ps = [p for p in pivots if p.start >= since]
    i = next((i for i, p in enumerate(ps) if p.kind == against and abs(p.price - worst) < 1e-9), None)
    if i is None:
        return None
    after = ps[i + 1:]
    levels = [(j, p) for j, p in enumerate(after) if p.kind == with_it and any(q.kind == against for q in after[j + 1:])]
    if not levels:
        return None
    j, level = max(levels, key=lambda x: (x[1].price * sign, -x[0]))
    hold = next(q for q in reversed(after[j + 1:]) if q.kind == against)
    return Turn(ps[i], level, hold) if (hold.price - worst) * sign > 1e-9 else None


