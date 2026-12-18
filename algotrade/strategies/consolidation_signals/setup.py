"""What the strategies on consolidation-scanner signals share about one opportunity: the candles and
signal it is made of, its bookkeeping, and the measurements and checks of an impulse, its pullback
and the candle that confirms an entry. Pure: no market data, no orders, no clock.

Directions are one calculation: ``sign`` is +1 for a long and -1 for a short; every price is
compared as ``(x - y) * sign``. "Best" is the favourable extreme of a candle (its high for a long),
"worst" the other one.

The rules that differ (when an impulse starts, where the stop goes, what refuses an entry) are each
strategy's own: ``cbc.machine`` and ``clsr.machine``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

from .config import Pullback

WATCHING, EXTENDED = "WATCHING", "EXTENDED"
ENTRY_READY, ENTERED, COMPLETED, INVALIDATED, EXPIRED = "ENTRY_READY", "ENTERED", "COMPLETED", "INVALIDATED", "EXPIRED"
TERMINAL = (COMPLETED, INVALIDATED, EXPIRED)
# Outcomes, recorded when an opportunity ends: what became of it.
TRADED, REJECTED, SUPERSEDED, NOT_ELIGIBLE = "TRADED", "REJECTED", "SUPERSEDED", "NOT_ELIGIBLE"


@dataclass(frozen=True)
class Bar:
    """One completed execution candle."""
    start: datetime
    end: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def range(self) -> float:
        return self.high - self.low


@dataclass(frozen=True)
class ScannerSignal:
    """A confirmed scanner signal, as the scanner gave it when it became available. Frozen."""
    id: str
    symbol: str
    sign: int                  # +1 long, -1 short
    signal: str                # the scanner's signal type: breakout, breakdown, bullish_sweep, bearish_sweep
    level: float               # breakout: the broken boundary; sweep: the reclaimed one
    support: float
    resistance: float
    scanner_atr: float
    scanner_timeframe: str
    confirmation_start: datetime
    confirmation_end: datetime
    available_at: datetime     # when the confirmation candle had completed
    fresh_candles: int         # the scanner's freshness, in scanner candles
    max_distance_atr: float    # the scanner's proximity limit, in scanner ATR
    record: dict = field(default_factory=dict, compare=False)  # the scanner's record then


@dataclass(frozen=True)
class Moment:
    """What the strategy knows besides the candle when it decides."""
    age: int               # scanner candles since the confirmation, the scanner's way (current one included)
    in_window: bool = True  # entries are allowed now (entry window and market sessions)


@dataclass
class Decision:
    """An entry decided on a candle's close. Filled, if at all, at the next tradable open."""
    at: datetime
    close: float
    stop: float
    target_rr: float
    max_price: float  # farthest acceptable fill: the proximity limit and the largest stop distance (and more)
    min_price: float  # nearest acceptable fill to the stop: the smallest stop distance
    retracement: float | None
    pullback_candles: int


@dataclass
class Setup:
    """One opportunity: a scanner signal and the execution candles since. ``bars[impulse_start:
    impulse_end + 1]`` is the impulse, the bars after it the pullback."""
    signal: ScannerSignal
    atr: float                     # execution ATR, frozen at activation
    activated_at: datetime
    state: str = WATCHING
    outcome: str = ""
    reasons: list[str] = field(default_factory=list)
    transitions: list[dict] = field(default_factory=list)
    bars: list[Bar] = field(default_factory=list)  # completed execution candles
    impulse_start: int = 0
    impulse_end: int | None = None  # index in ``bars`` of the candle with the impulse extreme
    decision: Decision | None = None
    holding: int = 0               # execution candles since the entry
    trade: dict = field(default_factory=dict)

    # ---- what the rules measure --------------------------------------------------
    @property
    def sign(self) -> int:
        return self.signal.sign

    @property
    def level(self) -> float:
        return self.signal.level

    @property
    def anchor(self) -> float:
        """Where the impulse is measured from: the scanner's level, unless a strategy says otherwise."""
        return self.level

    def best(self, b: Bar) -> float:
        """The favourable extreme of a candle: its high for a long."""
        return b.high if self.sign > 0 else b.low

    def worst(self, b: Bar) -> float:
        return b.low if self.sign > 0 else b.high

    @property
    def impulse_extreme(self) -> float | None:
        return None if self.impulse_end is None else self.best(self.bars[self.impulse_end])

    @property
    def impulse(self) -> list[Bar]:
        return [] if self.impulse_end is None else self.bars[self.impulse_start:self.impulse_end + 1]

    @property
    def pullback(self) -> list[Bar]:
        return [] if self.impulse_end is None else self.bars[self.impulse_end + 1:]

    def pullback_extreme(self, bars: list[Bar] | None = None) -> float | None:
        """The pullback low of a long, its high of a short."""
        bars = self.pullback if bars is None else bars
        return None if not bars else min(self.worst(b) * self.sign for b in bars) * self.sign

    def retracement(self, bars: list[Bar] | None = None) -> float | None:
        """(impulse high - pullback low) / (impulse high - anchor), for a long."""
        low, high = self.pullback_extreme(bars), self.impulse_extreme
        if low is None or high is None or (high - self.anchor) * self.sign <= 0:
            return None
        return (high - low) * self.sign / ((high - self.anchor) * self.sign)

    def distance(self, price: float) -> float:
        """From the level in the signal's direction, in scanner ATR, as the scanner measures it."""
        return (price - self.level) * self.sign / self.signal.scanner_atr

    def features(self) -> dict:
        """Of the impulse and the pullback; once an entry is decided, without the confirmation candle."""
        imp, pb = self.impulse, self.pullback
        if self.decision is not None:
            pb = pb[:self.decision.pullback_candles]
        avg = lambda xs: sum(xs) / len(xs) if xs else None
        ratio = lambda a, b: a / b if a is not None and b else None
        imp_range, pb_range = avg([b.range for b in imp]), avg([b.range for b in pb])
        imp_vol, pb_vol = avg([b.volume for b in imp]), avg([b.volume for b in pb])
        return {"impulse_extreme": self.impulse_extreme, "impulse_candles": len(imp),
                "impulse_size_atr": None if self.impulse_extreme is None else (self.impulse_extreme - self.anchor) * self.sign / self.atr,
                "pullback_high": max((b.high for b in pb), default=None), "pullback_low": min((b.low for b in pb), default=None),
                "pullback_candles": len(pb), "retracement": self.retracement(pb) if pb else None,
                "avg_impulse_range": imp_range, "avg_pullback_range": pb_range,
                "impulse_volume": sum(b.volume for b in imp), "pullback_volume": sum(b.volume for b in pb),
                "volume_contraction": ratio(pb_vol, imp_vol), "range_contraction": ratio(pb_range, imp_range)}

    # ---- bookkeeping ---------------------------------------------------------------
    def move(self, at: datetime, to: str, reason: str, **facts) -> None:
        self.transitions.append({"at": at.isoformat(), "from": self.state, "to": to, "reason": reason, **facts})
        self.state = to

    def end(self, at: datetime, state: str, outcome: str, reason: str, **facts) -> None:
        self.reasons.append(reason)
        self.outcome = outcome
        self.move(at, state, reason, **facts)

    @property
    def open(self) -> bool:
        return self.state not in TERMINAL

    @property
    def watched(self) -> int:
        """Execution candles seen since the activation."""
        return len(self.bars)

    def details(self) -> dict:
        s = self.signal
        return {"signal": {**{k: v for k, v in asdict(s).items() if k != "record"}, "record": s.record},
                "execution_atr": self.atr, "activated_at": self.activated_at.isoformat(), "state": self.state,
                "outcome": self.outcome, "reasons": self.reasons, "transitions": self.transitions,
                "features": self.features(), "decision": asdict(self.decision) if self.decision else None,
                "candles_watched": self.watched, "holding": self.holding, "trade": self.trade}


# ------------------------------------------------------------------------ shared checks
def confirmation(o: Setup, b: Bar, pb_rules: Pullback, lookback: int) -> tuple[list[Bar], float, float] | None:
    """Is ``b`` (the last of ``o.bars``, not counted in the pullback) a candle that confirms the end of
    the pullback? Returns (the pullback before it, its retracement, the pullback low), or None.

    The pullback has ``min_candles`` to ``max_candles`` candles and gives back ``min_retracement`` to
    ``max_retracement`` of the impulse; ``b`` moves in the signal's direction, closes beyond the
    extremes of the ``lookback`` candles before it, and leaves the pullback low intact; the optional
    contraction filters hold."""
    s, pb = o.sign, o.pullback[:-1]
    before = o.bars[-1 - lookback:-1]
    if len(before) < lookback or not pb_rules.min_candles <= len(pb) <= pb_rules.max_candles:
        return None
    r = o.retracement(pb)
    if r is None or not pb_rules.min_retracement <= r <= pb_rules.max_retracement:
        return None
    if (b.close - b.open) * s <= 0:
        return None  # not a candle in the signal's direction
    if (b.close - max(o.best(x) * s for x in before) * s) * s <= 0:
        return None  # doesn't close beyond the preceding candles
    low = o.pullback_extreme(pb)
    if (o.worst(b) - low) * s < 0:
        return None  # it broke the pullback low: the pullback isn't over
    if pb_rules.volume_contraction or pb_rules.range_contraction:
        imp = o.impulse
        ratio = lambda f: (sum(f(x) for x in pb) / len(pb)) / (sum(f(x) for x in imp) / len(imp)) if imp else None
        if pb_rules.volume_contraction:
            v = ratio(lambda x: x.volume) if sum(x.volume for x in imp) > 0 else None
            if v is None or v > pb_rules.max_volume_ratio:
                return None
        if pb_rules.range_contraction:
            v = ratio(lambda x: x.range) if sum(x.range for x in imp) > 0 else None
            if v is None or v > pb_rules.max_range_ratio:
                return None
    return pb, r, low


def refusal(o: Setup, price: float, stop: float, risk_rules, now: Moment) -> str:
    """Why an entry at ``price`` with ``stop`` is refused, or "": outside the entry window, too far
    from the level, or a stop nearer than ``min_stop_atr`` or farther than ``max_stop_atr``."""
    risk = (price - stop) * o.sign
    if not now.in_window:
        return "SESSION_RESTRICTED"
    if o.distance(price) > o.signal.max_distance_atr:
        return "EXTENDED_AT_ENTRY"
    if risk < risk_rules.min_stop_atr * o.atr:
        return "STOP_TOO_TIGHT"
    if risk > risk_rules.max_stop_atr * o.atr:
        return "STOP_TOO_WIDE"
    return ""


def fill_limits(o: Setup, stop: float, risk_rules, *more: float) -> tuple[float, float]:
    """(max_price, min_price) of the fill: within the proximity and the largest stop distance, and
    every price in ``more``; at least the smallest stop distance from the stop."""
    s = o.sign
    far = o.level + s * o.signal.max_distance_atr * o.signal.scanner_atr
    widest = stop + s * risk_rules.max_stop_atr * o.atr
    nearest = stop + s * risk_rules.min_stop_atr * o.atr
    pick = min if s > 0 else max
    return pick(far, widest, *more), nearest
