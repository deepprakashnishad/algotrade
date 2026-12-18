"""The price action of one CBC opportunity, on completed execution candles. Pure: no market data, no
orders, no clock. The same function decides in tests, in replays and anywhere else.

    WATCHING <-> EXTENDED -> IMPULSE -> PULLBACK -> ENTRY_READY -> ENTERED -> COMPLETED
    and INVALIDATED or EXPIRED from any state before the entry

Directions are one calculation: ``sign`` is +1 for a bullish breakout (long) and -1 for a bearish
breakdown (short); every price is compared as ``(x - y) * sign``. "Favourable" means beyond the
level in the signal's direction: higher for a long, lower for a short.

What all such strategies share (the opportunity's bookkeeping, the pullback measurements and the
confirmation candle) is in ``consolidation_signals.setup``. Rules and their order on each candle: docs/cbc.md.
"""

from __future__ import annotations

from datetime import datetime

from ..consolidation_signals.setup import (COMPLETED, ENTERED, ENTRY_READY, EXPIRED, EXTENDED, INVALIDATED,
                                           NOT_ELIGIBLE, REJECTED, SUPERSEDED, TERMINAL, TRADED, WATCHING, Bar,
                                           Decision, Moment, ScannerSignal, Setup, confirmation, fill_limits, refusal)
from .params import CBCParams

IMPULSE, PULLBACK = "IMPULSE", "PULLBACK"
WAITING = (WATCHING, EXTENDED, IMPULSE, PULLBACK)
Opportunity = Setup  # the impulse is measured from the broken level, the Setup default

__all__ = ["WATCHING", "EXTENDED", "IMPULSE", "PULLBACK", "ENTRY_READY", "ENTERED", "COMPLETED", "INVALIDATED",
           "EXPIRED", "TERMINAL", "WAITING", "TRADED", "REJECTED", "SUPERSEDED", "NOT_ELIGIBLE", "Bar", "Decision",
           "Moment", "Opportunity", "ScannerSignal", "step", "immediate"]


# ------------------------------------------------------------------------ rules
def step(o: Opportunity, b: Bar, now: Moment, p: CBCParams) -> Decision | None:
    """Advances ``o`` by one completed execution candle ``b`` (later than the activation). Returns the
    entry decision when the candle confirms an entry."""
    if o.state not in WAITING:
        return None
    o.bars.append(b)
    at, s = b.end, o.sign
    if now.age >= o.signal.fresh_candles:
        o.end(at, EXPIRED, EXPIRED, "SIGNAL_EXPIRED", age=now.age)
        return None
    if len(o.bars) > p.entry.max_setup_candles:
        o.end(at, EXPIRED, EXPIRED, "SETUP_TIMEOUT", candles=len(o.bars) - 1)
        return None
    if o.state in (WATCHING, EXTENDED):
        return _before_impulse(o, b, p)
    if (b.close - o.level) * s < 0:
        o.end(at, INVALIDATED, INVALIDATED, "CLOSED_THROUGH_LEVEL", close=b.close)
        return None
    if o.state == IMPULSE:
        if (o.best(b) - o.impulse_extreme) * s > 0:
            o.impulse_end = len(o.bars) - 1  # the impulse goes on
            return None
        o.move(at, PULLBACK, "PULLBACK_STARTED", impulse_extreme=o.impulse_extreme)
        return _pullback_candle(o, b, p)
    decision = _trigger(o, b, now, p)
    if decision is not None or not o.open:
        return decision
    if (o.best(b) - o.impulse_extreme) * s > 0:  # a new extreme before the entry: a new impulse
        o.impulse_end = len(o.bars) - 1
        o.move(at, IMPULSE, "NEW_EXTREME", impulse_extreme=o.impulse_extreme)
        return None
    return _pullback_candle(o, b, p)


def _before_impulse(o: Opportunity, b: Bar, p: CBCParams) -> None:
    """Earlier candles stayed short of the impulse size, so if it is reached, it is by this candle."""
    s = o.sign
    if (o.best(b) - o.level) * s >= p.impulse.min_atr * o.atr:
        o.impulse_end = len(o.bars) - 1
        o.move(b.end, IMPULSE, "IMPULSE", impulse_extreme=o.impulse_extreme,
               size_atr=(o.impulse_extreme - o.level) * s / o.atr)
        return None
    far = o.distance(b.close) > o.signal.max_distance_atr
    if far and o.state == WATCHING:
        o.move(b.end, EXTENDED, "EXTENDED", distance_atr=o.distance(b.close))
    elif not far and o.state == EXTENDED:
        o.move(b.end, WATCHING, "BACK_WITHIN_PROXIMITY", distance_atr=o.distance(b.close))
    return None


def _pullback_candle(o: Opportunity, b: Bar, p: CBCParams) -> None:
    """``b`` is part of the pullback now. Too deep or too long ends the setup."""
    r = o.retracement()
    if r is not None and r > p.pullback.max_retracement:
        o.end(b.end, INVALIDATED, INVALIDATED, "RETRACEMENT_TOO_DEEP", retracement=r)
    elif len(o.pullback) > p.pullback.max_candles:
        o.end(b.end, INVALIDATED, INVALIDATED, "PULLBACK_TOO_LONG", candles=len(o.pullback))
    return None


def _trigger(o: Opportunity, b: Bar, now: Moment, p: CBCParams) -> Decision | None:
    """Is ``b`` (not yet counted in the pullback) the confirmation candle? None if not, also when it
    would have been but a limit refuses it (then the opportunity ends)."""
    found = confirmation(o, b, p.pullback, p.entry.lookback)
    if found is None:
        return None
    pb, r, low = found
    s = o.sign
    # The entry is confirmed on price; now the limits, each of which ends the opportunity.
    o.move(b.end, ENTRY_READY, "ENTRY_CONFIRMED", close=b.close, retracement=r, pullback_candles=len(pb))
    stop = low - s * p.risk.stop_buffer_atr * o.atr
    why = refusal(o, b.close, stop, p.risk, now)
    if why:
        o.end(b.end, INVALIDATED, REJECTED, why, risk_atr=(b.close - stop) * s / o.atr, distance_atr=o.distance(b.close))
        return None
    o.decision = Decision(b.end, b.close, stop, p.risk.target_rr, *fill_limits(o, stop, p.risk), r, len(pb))
    return o.decision


def immediate(o: Opportunity, price: float, at: datetime, now: Moment, p: CBCParams) -> Decision | None:
    """The baseline: an entry at the next tradable price after the scanner signal, with the stop beyond
    the breakout level by the same buffer, the same stop limits, target and exits."""
    s = o.sign
    stop = o.level - s * p.risk.stop_buffer_atr * o.atr
    why = "SESSION_RESTRICTED" if not now.in_window else "BACK_THROUGH_LEVEL" if o.distance(price) < 0 \
        else refusal(o, price, stop, p.risk, now)
    o.move(at, ENTRY_READY, "BASELINE_ENTRY", close=price)
    if why:
        o.end(at, INVALIDATED, REJECTED, why, risk_atr=(price - stop) * s / o.atr, distance_atr=o.distance(price))
        return None
    o.decision = Decision(at, price, stop, p.risk.target_rr, *fill_limits(o, stop, p.risk), None, 0)
    return o.decision
