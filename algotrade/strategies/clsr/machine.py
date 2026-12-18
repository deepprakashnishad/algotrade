"""The price action of one CLSR opportunity, on completed execution candles. Pure: no market data, no
orders, no clock. The same function decides in tests, in replays and anywhere else.

    WATCHING <-> EXTENDED -> STRUCTURE_SHIFT <-> PULLBACK -> ENTRY_READY -> ENTERED -> COMPLETED
    and INVALIDATED or EXPIRED from any state before the entry

``sign`` is +1 after a bullish sweep (a failed breakdown: long) and -1 after a bearish sweep (a failed
breakout: short); every price is compared as ``(x - y) * sign``. For a long: the level is the
reclaimed support, the sweep extreme the sweep low, the opposite boundary the resistance, the
opposing swing a swing high; for a short each is mirrored.

The opportunity's candles start ``structure.lookback_candles`` before the activation, so that swings
formed during the sweep can be found; ``first`` is the first candle after the activation. Rules and
their order on each candle: docs/clsr.md. What CLSR shares with CBC (bookkeeping, pullback
measurements, the confirmation candle, stop and proximity limits): ``consolidation_signals.setup``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..consolidation_signals.setup import (COMPLETED, ENTERED, ENTRY_READY, EXPIRED, EXTENDED, INVALIDATED,
                                           NOT_ELIGIBLE, REJECTED, SUPERSEDED, TERMINAL, TRADED, WATCHING, Bar,
                                           Decision, Moment, ScannerSignal, Setup, confirmation, fill_limits, refusal)
from ..consolidation_signals.structure import last_swing
from .params import CLSRParams

STRUCTURE_SHIFT, PULLBACK = "STRUCTURE_SHIFT", "PULLBACK"
WAITING = (WATCHING, EXTENDED, STRUCTURE_SHIFT, PULLBACK)

__all__ = ["WATCHING", "EXTENDED", "STRUCTURE_SHIFT", "PULLBACK", "ENTRY_READY", "ENTERED", "COMPLETED",
           "INVALIDATED", "EXPIRED", "TERMINAL", "WAITING", "TRADED", "REJECTED", "SUPERSEDED", "NOT_ELIGIBLE",
           "Bar", "Decision", "Moment", "ScannerSignal", "Reversal", "step", "immediate", "available_rr"]


@dataclass
class Reversal(Setup):
    first: int = 0                  # index in ``bars`` of the first candle after the activation
    shift: dict | None = None       # the structure shift: broken swing, anchor, when
    notes: list[dict] = field(default_factory=list)  # checks that failed without a change of state

    @property
    def anchor(self) -> float:
        """The impulse starts at the adverse extreme before the structure shift (a long: a low)."""
        return self.level if self.shift is None else self.worst(self.bars[self.impulse_start])

    @property
    def sweep_extreme(self) -> float:
        return self.signal.record["sweep_extreme"]

    @property
    def opposite(self) -> float:
        """The other boundary of the consolidation: the obstacle in the trade's way."""
        return self.signal.resistance if self.sign > 0 else self.signal.support

    @property
    def watched(self) -> int:
        return len(self.bars) - self.first

    def features(self) -> dict:
        out = super().features()
        out |= {"broken_level": self.shift["broken_level"] if self.shift else None,
                "impulse_anchor": self.anchor if self.shift else None,
                "candles_to_shift": self.shift["candles_after_activation"] if self.shift else None,
                "sweep_extreme": self.sweep_extreme, "opposite_boundary": self.opposite}
        return out


def available_rr(o: Reversal, price: float, stop: float) -> float | None:
    """Room to the opposite boundary in multiples of the risk."""
    risk = (price - stop) * o.sign
    return (o.opposite - price) * o.sign / risk if risk > 0 else None


def stop_price(o: Reversal, pullback_extreme: float | None, p: CLSRParams) -> float:
    """Local structure: beyond the pullback extreme; sweep extreme: beyond the sweep's. Never moved."""
    base = o.sweep_extreme if p.risk.stop_model == "sweep_extreme" or pullback_extreme is None else pullback_extreme
    return base - o.sign * p.risk.stop_buffer_atr * o.atr


def _limits(o: Reversal, price: float, stop: float, now: Moment, p: CLSRParams) -> tuple[str, tuple[float, ...]]:
    """Why an entry at ``price`` is refused (or ""), and the furthest fill the reward filter allows."""
    why = refusal(o, price, stop, p.risk, now)
    if not p.risk.reward_filter:
        return why, ()
    k = p.risk.available_rr
    rr = available_rr(o, price, stop)
    if not why and (rr is None or rr < k):
        why = "INSUFFICIENT_REWARD"
    return why, ((o.opposite + k * stop) / (1 + k),)  # where (opposite - fill) = k (fill - stop)


# ------------------------------------------------------------------------ rules
def step(o: Reversal, b: Bar, now: Moment, p: CLSRParams) -> Decision | None:
    """Advances ``o`` by one completed execution candle ``b`` (later than the activation). Returns the
    entry decision when the candle confirms an entry."""
    if o.state not in WAITING:
        return None
    o.bars.append(b)
    at, s = b.end, o.sign
    if now.age >= o.signal.fresh_candles:
        o.end(at, EXPIRED, EXPIRED, "SIGNAL_EXPIRED", age=now.age)
        return None
    if o.watched > p.entry.max_setup_candles:
        o.end(at, EXPIRED, EXPIRED, "SETUP_TIMEOUT", candles=o.watched - 1)
        return None
    if (o.worst(b) - o.sweep_extreme) * s < 0:
        o.end(at, INVALIDATED, INVALIDATED, "SWEEP_EXTREME_BROKEN", extreme=o.worst(b))
        return None
    if (b.close - o.level) * s < 0:
        o.end(at, INVALIDATED, INVALIDATED, "RECLAIM_LOST", close=b.close)
        return None
    if o.state in (WATCHING, EXTENDED):
        return _before_shift(o, b, p)
    if o.state == STRUCTURE_SHIFT:
        if (o.best(b) - o.impulse_extreme) * s > 0:
            o.impulse_end = len(o.bars) - 1  # the impulse goes on
            return None
        o.move(at, PULLBACK, "PULLBACK_STARTED", impulse_extreme=o.impulse_extreme)
        return _pullback_candle(o, b, p)
    decision = _trigger(o, b, now, p)
    if decision is not None or not o.open:
        return decision
    if (o.best(b) - o.impulse_extreme) * s > 0:  # a new extreme before the entry: the impulse goes on
        o.impulse_end = len(o.bars) - 1
        o.move(at, STRUCTURE_SHIFT, "NEW_EXTREME", impulse_extreme=o.impulse_extreme)
        return None
    return _pullback_candle(o, b, p)


def _before_shift(o: Reversal, b: Bar, p: CLSRParams) -> None:
    """A long: does ``b`` close above the most recent swing high known once ``b`` completed? A swing
    that ``b`` itself confirms counts: its high is at least ``b``'s, so ``b`` can't break it, and an
    older, lower swing high is not the most recent any more."""
    s, k, st = o.sign, len(o.bars) - 1, p.structure
    swing = last_swing(o.bars, st.pivot_left, st.pivot_right, s)
    beyond = None if swing is None else (b.close - swing.price) * s
    if beyond is not None and beyond > 0 and beyond >= st.shift_atr * o.atr:
        after = range(swing.index + 1, k + 1)
        anchor = min(after, key=lambda i: (o.worst(o.bars[i]) * s, -i))  # the lowest low after the swing, the latest if equal
        end = max(range(anchor, k + 1), key=lambda i: (o.best(o.bars[i]) * s, i))
        size = (o.best(o.bars[end]) - o.worst(o.bars[anchor])) * s
        if size > 0 and size >= p.impulse.min_atr * o.atr:
            o.impulse_start, o.impulse_end = anchor, end
            o.shift = {"broken_level": swing.price, "swing": swing.facts(), "at": b.end.isoformat(),
                       "candles_after_activation": o.watched}
            o.move(b.end, STRUCTURE_SHIFT, "STRUCTURE_SHIFT", broken_level=swing.price, close=b.close,
                   impulse_anchor=o.anchor, impulse_extreme=o.impulse_extreme, size_atr=size / o.atr)
            return None
        o.notes.append({"at": b.end.isoformat(), "reason": "WEAK_IMPULSE", "size_atr": size / o.atr})
    far = o.distance(b.close) > o.signal.max_distance_atr
    if far and o.state == WATCHING:
        o.move(b.end, EXTENDED, "EXTENDED", distance_atr=o.distance(b.close))
    elif not far and o.state == EXTENDED:
        o.move(b.end, WATCHING, "BACK_WITHIN_PROXIMITY", distance_atr=o.distance(b.close))
    return None


def _pullback_candle(o: Reversal, b: Bar, p: CLSRParams) -> None:
    """``b`` is part of the pullback now. Too deep or too long ends the setup."""
    r = o.retracement()
    if r is not None and r > p.pullback.max_retracement:
        o.end(b.end, INVALIDATED, INVALIDATED, "RETRACEMENT_TOO_DEEP", retracement=r)
    elif len(o.pullback) > p.pullback.max_candles:
        o.end(b.end, INVALIDATED, INVALIDATED, "PULLBACK_TOO_LONG", candles=len(o.pullback))
    return None


def _trigger(o: Reversal, b: Bar, now: Moment, p: CLSRParams) -> Decision | None:
    """Is ``b`` (not yet counted in the pullback) the confirmation candle? None if not, also when it
    would have been but a limit refuses it (then the opportunity ends)."""
    found = confirmation(o, b, p.pullback, p.entry.lookback)
    if found is None:
        return None
    pb, r, low = found
    s = o.sign
    o.move(b.end, ENTRY_READY, "ENTRY_CONFIRMED", close=b.close, retracement=r, pullback_candles=len(pb))
    stop = stop_price(o, low, p)
    why, cap = _limits(o, b.close, stop, now, p)
    if why:
        o.end(b.end, INVALIDATED, REJECTED, why, risk_atr=(b.close - stop) * s / o.atr, distance_atr=o.distance(b.close),
              available_rr=available_rr(o, b.close, stop), stop_model=p.risk.stop_model)
        return None
    o.decision = Decision(b.end, b.close, stop, p.risk.target_rr, *fill_limits(o, stop, p.risk, *cap), r, len(pb))
    return o.decision


def immediate(o: Reversal, price: float, at: datetime, now: Moment, p: CLSRParams) -> Decision | None:
    """The baseline: an entry at the next tradable price after the scanner signal, with the stop beyond
    the sweep extreme by the same buffer (there is no local structure yet), the same stop limits,
    reward filter, target and exits."""
    s = o.sign
    stop = stop_price(o, None, p)
    why, cap = _limits(o, price, stop, now, p)
    if not now.in_window:
        why = "SESSION_RESTRICTED"
    elif o.distance(price) < 0:
        why = "BACK_THROUGH_LEVEL"
    o.move(at, ENTRY_READY, "BASELINE_ENTRY", close=price)
    if why:
        o.end(at, INVALIDATED, REJECTED, why, risk_atr=(price - stop) * s / o.atr, distance_atr=o.distance(price),
              available_rr=available_rr(o, price, stop), stop_model="sweep_extreme")
        return None
    o.decision = Decision(at, price, stop, p.risk.target_rr, *fill_limits(o, stop, p.risk, *cap), None, 0)
    return o.decision
