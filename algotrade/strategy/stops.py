"""Stop-loss and target specifications, plus the pure-logic trackers that apply them.

A strategy says *what* it wants (e.g. "trail 20 points behind the best price,
measured on the underlying"); the execution engine owns the tracker and acts
on it. Stops can be measured on the underlying (signal instrument) or on the
traded instrument (e.g. the option premium).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from ..codec import saved


@saved
class PriceRef(str, enum.Enum):
    UNDERLYING = "UNDERLYING"  # the instrument the signal was generated on
    TRADED = "TRADED"  # the instrument actually bought/sold (e.g. the option)


def _distance(entry: float, points: float | None, percent: float | None) -> float:
    if points is not None:
        return float(points)
    if percent is not None:
        return entry * percent / 100.0
    raise ValueError("need points or percent")


@saved
@dataclass(frozen=True)
class FixedStop:
    """Absolute ``price``, or ``points``/``percent`` away from the entry."""

    price: float | None = None
    points: float | None = None
    percent: float | None = None
    ref: PriceRef = PriceRef.UNDERLYING

    def __post_init__(self):
        if sum(x is not None for x in (self.price, self.points, self.percent)) != 1:
            raise ValueError("FixedStop needs exactly one of price, points, percent")

    def initial(self, entry: float, sign: int) -> float:
        if self.price is not None:
            return self.price
        return entry - sign * _distance(entry, self.points, self.percent)


@saved
@dataclass(frozen=True)
class TrailingStop:
    """Starts ``initial_*`` from entry, then follows the best price at ``trail_*``
    once the trade is ``activate_after_points`` in profit. Never loosens."""

    initial_points: float | None = None
    initial_percent: float | None = None
    trail_points: float | None = None
    trail_percent: float | None = None
    activate_after_points: float = 0.0
    ref: PriceRef = PriceRef.UNDERLYING

    def __post_init__(self):
        if (self.initial_points is None) == (self.initial_percent is None):
            raise ValueError("TrailingStop needs exactly one of initial_points, initial_percent")
        if (self.trail_points is None) == (self.trail_percent is None):
            raise ValueError("TrailingStop needs exactly one of trail_points, trail_percent")

    def initial(self, entry: float, sign: int) -> float:
        return entry - sign * _distance(entry, self.initial_points, self.initial_percent)


@saved
@dataclass(frozen=True)
class StructureStop:
    """A level from market structure (swing low/high, candle low, VWAP band...)
    chosen by the strategy, with an optional buffer. The strategy may later
    tighten it to a new structure level; it can never be loosened."""

    level: float
    buffer: float = 0.0
    ref: PriceRef = PriceRef.UNDERLYING

    def initial(self, entry: float, sign: int) -> float:
        return self.level - sign * self.buffer


StopSpec = FixedStop | TrailingStop | StructureStop


@saved
@dataclass(frozen=True)
class Target:
    """Exactly one of: absolute ``price``, ``points``/``percent`` from entry, or
    ``rr`` (risk-reward multiple of the initial stop distance). Measured on the
    same price reference as the stop."""

    price: float | None = None
    points: float | None = None
    percent: float | None = None
    rr: float | None = None

    def __post_init__(self):
        if sum(x is not None for x in (self.price, self.points, self.percent, self.rr)) != 1:
            raise ValueError("Target needs exactly one of price, points, percent, rr")
        if self.rr is not None and self.rr <= 0:
            raise ValueError("rr must be positive")

    def level(self, entry: float, sign: int, initial_risk: float) -> float:
        if self.price is not None:
            return self.price
        if self.rr is not None:
            return entry + sign * self.rr * initial_risk
        return entry + sign * _distance(entry, self.points, self.percent)


class InvalidStop(ValueError):
    pass


@saved
class StopTracker:
    """Tracks the live stop/target for one position on one price reference.

    ``sign`` is +1 when profit comes from this price going up, -1 when from it
    going down. For an option bought on a bearish signal the underlying sign is
    -1 while the premium (TRADED) sign is +1.
    """

    def __init__(self, spec: StopSpec, entry: float, sign: int, target: Target | None = None):
        self.spec = spec
        self.entry = entry
        self.sign = sign
        self.stop = spec.initial(entry, sign)
        if (self.entry - self.stop) * sign <= 0:
            raise InvalidStop(
                f"stop {self.stop} is not on the losing side of entry {entry} for sign {sign}"
            )
        self.initial_risk = abs(entry - self.stop)
        self.target = target.level(entry, sign, self.initial_risk) if target else None
        if self.target is not None and (self.target - entry) * sign <= 0:
            raise InvalidStop(f"target {self.target} is not on the profit side of entry {entry}")
        self.best = entry

    def update(self, price: float) -> None:
        if (price - self.best) * self.sign > 0:
            self.best = price
        if isinstance(self.spec, TrailingStop):
            if (self.best - self.entry) * self.sign >= self.spec.activate_after_points:
                trail = _distance(self.best, self.spec.trail_points, self.spec.trail_percent)
                self._tighten_to(self.best - self.sign * trail)

    def tighten(self, level: float) -> bool:
        """Move the stop closer to price. Requests to loosen it are ignored."""
        return self._tighten_to(level)

    def _tighten_to(self, level: float) -> bool:
        if (level - self.stop) * self.sign > 0:
            self.stop = level
            return True
        return False

    def check(self, price: float) -> str | None:
        """Returns 'STOP' or 'TARGET' if hit at ``price``."""
        if (price - self.stop) * self.sign <= 0:
            return "STOP"
        if self.target is not None and (price - self.target) * self.sign >= 0:
            return "TARGET"
        return None
