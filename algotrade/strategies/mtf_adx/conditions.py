"""Pure decision logic: mandatory conditions, SMA proximity, momentum-extension
checks, pivots. No I/O, no state, so it is shared by live, shadow and replay.

Direction is isolated in ``Rules``: ``BuyRules`` implements the BUY setup. A
SELL version only needs a mirrored Rules class; the state machine, filters,
exits and journaling work off ``rules.sign``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ...codec import saved
from ...indicators import Snapshot
from .params import StrategyParams


def sma_distance(candle: Snapshot, sma: float) -> float:
    """0 if the SMA lies inside the candle's high-low range, else the distance to
    the nearer end of the range."""
    if candle.low <= sma <= candle.high:
        return 0.0
    return min(abs(sma - candle.high), abs(sma - candle.low))


def _ready(*snaps: Snapshot | None, attrs=("adx", "plus_di", "minus_di")) -> bool:
    return all(s is not None and all(getattr(s, a) is not None for a in attrs) for s in snaps)


@saved
@dataclass
class Evaluation:
    """Mandatory-condition result at one decision time."""

    ok: bool
    ready: bool
    conditions: dict[str, bool]
    values: dict[str, float | None]

    @property
    def failed(self) -> list[str]:
        return [k for k, v in self.conditions.items() if not v]


class BuyRules:
    side = "BUY"
    sign = 1

    def __init__(self, p: StrategyParams):
        self.p = p

    # ---- setup -----------------------------------------------------------
    def is_setup_candle(self, c: Snapshot) -> bool:
        return c.bearish  # close < open

    def trigger_price(self, setup: Snapshot) -> float:
        return setup.open

    def stop_price(self, setup: Snapshot, tick: float) -> float:
        return round(setup.low - self.p.stop_buffer_ticks * tick, 2)

    def invalidation_level(self, setup: Snapshot) -> float:
        return setup.low  # price reaching or breaching this kills the setup

    def breached(self, price: float, setup: Snapshot) -> bool:
        return price <= setup.low

    def crossed(self, prev_price: float, price: float, trigger: float) -> bool:
        return prev_price <= trigger < price

    def candle_in_direction(self, open_: float, price: float) -> bool:
        return price > open_  # forming candle bullish at trigger time

    def confirmation_ok(self, c: Snapshot, trigger: float, setup: Snapshot) -> bool:
        return c.bullish and c.close > trigger and c.low > setup.low

    # ---- mandatory conditions -------------------------------------------
    def mandatory(self, s2: list[Snapshot], s5: list[Snapshot], s15: list[Snapshot]) -> Evaluation:
        """``s2``/``s5``/``s15``: the last two completed snapshots (oldest first)."""
        p = self.p
        c2, p2 = (s2[-1], s2[-2]) if len(s2) >= 2 else (None, None)
        c5, p5 = (s5[-1], s5[-2]) if len(s5) >= 2 else (None, None)
        c15 = s15[-1] if s15 else None
        ready = (_ready(c2, p2, attrs=("adx", "plus_di", "minus_di", "sma20", "sma200", "atr"))
                 and _ready(c5, p5, attrs=("adx",)) and _ready(c15, attrs=("plus_di", "minus_di", "adx")))
        if not ready:
            return Evaluation(False, False, {"indicators_ready": False}, {})
        cond = {
            "2m_sma20_above_sma200": c2.sma20 > c2.sma200,
            "2m_sma20_rising": c2.sma20 > p2.sma20,
            "2m_adx_above_min": c2.adx > p.adx_min_2m,
            "2m_adx_rising": c2.adx > p2.adx,
            "2m_plus_di_rising": c2.plus_di > p2.plus_di,
            "2m_minus_di_falling": c2.minus_di < p2.minus_di,
            "5m_adx_rising": c5.adx > p5.adx,
            "15m_plus_di_above_minus_di": c15.plus_di > c15.minus_di,
        }
        values = {
            "2m_sma20": c2.sma20, "2m_sma20_prev": p2.sma20, "2m_sma200": c2.sma200,
            "2m_adx": c2.adx, "2m_adx_prev": p2.adx, "2m_plus_di": c2.plus_di, "2m_plus_di_prev": p2.plus_di,
            "2m_minus_di": c2.minus_di, "2m_minus_di_prev": p2.minus_di, "2m_atr": c2.atr, "2m_vwap": c2.vwap,
            "5m_adx": c5.adx, "5m_adx_prev": p5.adx, "5m_plus_di": c5.plus_di, "5m_minus_di": c5.minus_di,
            "15m_adx": c15.adx, "15m_plus_di": c15.plus_di, "15m_minus_di": c15.minus_di,
            "15m_adx_prev": s15[-2].adx if len(s15) >= 2 else None,
        }
        return Evaluation(all(cond.values()), True, cond, values)

    def proximity(self, setup: Snapshot, adx15: float, adx15_prev: float | None,
                  controlled: bool) -> tuple[bool, float, float | None, str]:
        """Returns (ok, distance, max_allowed or None, rule)."""
        d = sma_distance(setup, setup.sma20)
        atr = setup.atr
        if controlled:  # Filter D replaces the baseline exception
            f = self.p.filters
            rising = adx15_prev is not None and adx15 > adx15_prev
            mult = f.d_strong_rising_max_distance_atr if (adx15 > f.d_strong_adx and rising) \
                else f.d_base_max_distance_atr
            return d <= mult * atr, d, mult * atr, f"controlled({mult}ATR)"
        if adx15 > self.p.strong_trend_adx_15m:
            return True, d, None, "strong_trend_exception"
        lim = self.p.proximity_max_atr * atr
        return d <= lim, d, lim, "baseline"

    # ---- in-trade momentum ----------------------------------------------
    def extension_ok(self, s2: list[Snapshot]) -> tuple[bool, dict[str, bool]]:
        if len(s2) < 2 or not _ready(s2[-1], s2[-2], attrs=("adx", "plus_di", "minus_di", "sma20")):
            return False, {"indicators_ready": False}
        c, pv = s2[-1], s2[-2]
        cond = {
            "adx_above_min": c.adx > self.p.adx_min_2m,
            "adx_rising": c.adx > pv.adx,
            "plus_di_above_minus_di": c.plus_di > c.minus_di,
            "plus_di_rising": c.plus_di > pv.plus_di,
            "minus_di_falling": c.minus_di < pv.minus_di,
            "sma20_rising": c.sma20 > pv.sma20,
        }
        return all(cond.values()), cond

    def r_level(self, entry: float, risk: float, n: float) -> float:
        return entry + self.sign * n * risk

    def r_multiple(self, entry: float, risk: float, price: float) -> float:
        return (price - entry) * self.sign / risk if risk > 0 else 0.0


# ---- market structure helpers (only confirmed information) ----------------

def confirmed_pivots(snaps: list[Snapshot], k: int) -> tuple[list[tuple[datetime, float]], list[tuple[datetime, float]]]:
    """Swing highs/lows with ``k`` lower highs (higher lows) on EACH side. A pivot
    at index i is only confirmed once candle i+k has closed, so the last k
    candles can never be pivots: no future information is used."""
    highs, lows = [], []
    for i in range(k, len(snaps) - k):
        h, l = snaps[i].high, snaps[i].low
        if all(h > snaps[j].high for j in range(i - k, i + k + 1) if j != i):
            highs.append((snaps[i].start, h))
        if all(l < snaps[j].low for j in range(i - k, i + k + 1) if j != i):
            lows.append((snaps[i].start, l))
    return highs, lows


def previous_day_high(snaps: list[Snapshot], today: date) -> float | None:
    prev = [s for s in snaps if s.start.date() < today]
    if not prev:
        return None
    d = prev[-1].start.date()
    return max(s.high for s in prev if s.start.date() == d)


def opening_range_high(snaps: list[Snapshot], today: date, session_open: datetime, minutes: int,
                       now: datetime) -> float | None:
    end = session_open + timedelta(minutes=minutes)
    if now < end:
        return None  # opening range not complete yet
    inside = [s for s in snaps if s.start.date() == today and session_open <= s.start < end]
    return max(s.high for s in inside) if inside else None
