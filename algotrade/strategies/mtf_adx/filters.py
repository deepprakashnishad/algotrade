"""Optional filters A-J. Each is an independent module evaluated at the entry
decision. All filters are evaluated for every opportunity and recorded in the
journal (so their effectiveness can be studied), but only the filters enabled
for a variant can block it. All are disabled for the real baseline (V0).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ...clock import at
from ...config import ChargesConfig
from ...execution.charges import round_trip_charges
from ...indicators import Snapshot
from ...models import Candle, Instrument, Side, Tick
from .conditions import BuyRules, confirmed_pivots, opening_range_high, previous_day_high, sma_distance
from .params import StrategyParams


@dataclass
class FilterContext:
    rules: BuyRules
    p: StrategyParams
    instrument: Instrument
    quantity: int
    setup: Snapshot
    trigger: float
    stop: float
    entry_price: float  # proposed (theoretical) entry price
    s2: list[Snapshot]  # completed 2m snapshots, oldest first (history)
    s5: list[Snapshot]
    s15: list[Snapshot]
    now: datetime
    forming2: Candle | None = None  # the forming 2m candle (trigger candle), if any
    tick: Tick | None = None
    charges: ChargesConfig | None = None
    session_open: str = "09:15"

    @property
    def risk(self) -> float:
        return (self.entry_price - self.stop) * self.rules.sign


@dataclass
class FilterResult:
    code: str
    passed: bool
    detail: dict = field(default_factory=dict)


def _r(x: float | None, n: int = 4):
    return None if x is None else round(x, n)


def filter_a(fc: FilterContext) -> FilterResult:
    """Multi-timeframe DI alignment: +DI > -DI on 2m, 5m and 15m."""
    vals = {}
    ok = True
    for name, s in (("2m", fc.s2), ("5m", fc.s5), ("15m", fc.s15)):
        c = s[-1] if s else None
        good = c is not None and c.plus_di is not None and c.plus_di > c.minus_di
        vals[name] = good
        ok &= good
    return FilterResult("A", ok, vals)


def filter_b(fc: FilterContext) -> FilterResult:
    """SMA 20 rising across three consecutive completed 2m candles
    (s[-4] < s[-3] < s[-2] < s[-1])."""
    s = [x.sma20 for x in fc.s2[-4:]]
    ok = len(s) == 4 and None not in s and s[0] < s[1] < s[2] < s[3]
    return FilterResult("B", ok, {"sma20_last4": [_r(x) for x in s]})


def filter_c(fc: FilterContext) -> FilterResult:
    """Setup candle range within [min, max] x ATR, and the initial stop distance
    within configured ATR and tick bounds. Unsuitable setups are rejected; the
    stop is never widened."""
    f, atr, tick = fc.p.filters, fc.setup.atr, fc.instrument.tick_size
    rng_atr = fc.setup.range / atr if atr else None
    stop_dist = abs(fc.entry_price - fc.stop)
    stop_atr = stop_dist / atr if atr else None
    stop_ticks = round(stop_dist / tick) if tick else None
    ok = (rng_atr is not None and f.c_min_range_atr <= rng_atr <= f.c_max_range_atr
          and f.c_min_stop_atr <= stop_atr <= f.c_max_stop_atr
          and f.c_min_stop_ticks <= stop_ticks <= f.c_max_stop_ticks)
    return FilterResult("C", bool(ok), {"range_atr": _r(rng_atr), "stop_atr": _r(stop_atr), "stop_ticks": stop_ticks})


def filter_d(fc: FilterContext) -> FilterResult:
    """Controlled SMA extension (replaces the baseline strong-trend exception) and
    a maximum distance between the entry price and SMA 20."""
    f = fc.p.filters
    c15, p15 = (fc.s15[-1], fc.s15[-2]) if len(fc.s15) >= 2 else (fc.s15[-1] if fc.s15 else None, None)
    ok_prox, dist, lim, rule = fc.rules.proximity(fc.setup, c15.adx, p15.adx if p15 else None, controlled=True)
    sma_now = fc.s2[-1].sma20
    atr = fc.s2[-1].atr
    entry_dist = abs(fc.entry_price - sma_now)
    ok_entry = entry_dist <= f.d_max_entry_sma_distance_atr * atr
    return FilterResult("D", ok_prox and ok_entry, {"setup_distance": _r(dist), "max_distance": _r(lim), "rule": rule,
                                                    "entry_sma_distance_atr": _r(entry_dist / atr if atr else None)})


def filter_e(fc: FilterContext) -> FilterResult:
    """Price above session VWAP, and VWAP rising across the last three completed
    2m candles (v[-3] < v[-2] < v[-1])."""
    v = [x.vwap for x in fc.s2[-3:]]
    vw = fc.s2[-1].vwap if fc.s2 else None
    above = vw is not None and fc.entry_price > vw
    rising = len(v) == 3 and None not in v and v[0] < v[1] < v[2] and all(
        x.start.date() == fc.now.date() for x in fc.s2[-3:])
    return FilterResult("E", above and rising, {"vwap": _r(vw), "above": above, "rising": rising})


def filter_f(fc: FilterContext) -> FilterResult:
    """SMA 20 at least x ATR above SMA 200."""
    c = fc.s2[-1]
    sep = (c.sma20 - c.sma200) * fc.rules.sign / c.atr if c.atr else None
    return FilterResult("F", sep is not None and sep >= fc.p.filters.f_min_separation_atr, {"separation_atr": _r(sep)})


def nearest_resistance(fc: FilterContext) -> tuple[float | None, dict]:
    f = fc.p.filters
    hist = fc.s2[-f.g_pivot_lookback:]
    highs, _ = confirmed_pivots(hist, f.g_pivot_strength)
    today = fc.now.date()
    pdh = previous_day_high(list(fc.s2), today)
    orh = opening_range_high(list(fc.s2), today, at(today, fc.session_open), f.g_opening_range_minutes, fc.now)
    cands = {"swing_highs": [h for _, h in highs], "prev_day_high": pdh, "opening_range_high": orh}
    levels = [h for _, h in highs] + [x for x in (pdh, orh) if x is not None]
    above = [x for x in levels if x > fc.entry_price]
    return (min(above) if above else None), cands


def filter_g(fc: FilterContext) -> FilterResult:
    """Enough room to the nearest resistance above entry (confirmed swing highs,
    previous day high, opening range high)."""
    res, cands = nearest_resistance(fc)
    risk = fc.risk
    space_r = (res - fc.entry_price) / risk if (res is not None and risk > 0) else None
    ok = res is None or (space_r is not None and space_r >= fc.p.filters.g_min_reward_r)
    return FilterResult("G", ok, {"resistance": _r(res), "reward_space_r": _r(space_r),
                                  "prev_day_high": _r(cands["prev_day_high"]),
                                  "opening_range_high": _r(cands["opening_range_high"]),
                                  "swing_highs": [_r(x) for x in cands["swing_highs"][-5:]]})


def filter_h(fc: FilterContext) -> FilterResult:
    """Volume: setup candle not climactic, and the trigger candle's volume,
    PROJECTED to a full candle from elapsed time, at least x times the average
    of the 20 completed candles before the setup."""
    f = fc.p.filters
    idx = next((i for i in range(len(fc.s2) - 1, -1, -1) if fc.s2[i].start == fc.setup.start), None)
    prev = fc.s2[idx - 1] if idx else None
    avg = prev.vol_sma20 if prev is not None else None
    setup_ratio = fc.setup.volume / avg if avg else None
    proj = None
    if fc.forming2 is not None:
        elapsed = max(f.h_min_elapsed_s, (fc.now - fc.forming2.start).total_seconds())
        proj = fc.forming2.volume * (fc.forming2.timeframe * 60) / elapsed
    elif fc.s2 and fc.s2[-1].start > fc.setup.start:
        proj = fc.s2[-1].volume  # trigger candle already complete (confirmation modes)
    trig_ratio = proj / avg if (proj is not None and avg) else None
    ok = (setup_ratio is not None and setup_ratio <= f.h_setup_max_ratio
          and trig_ratio is not None and trig_ratio >= f.h_trigger_min_ratio)
    return FilterResult("H", ok, {"setup_volume": fc.setup.volume, "avg20": _r(avg, 1),
                                  "prev_volume": prev.volume if prev else None,
                                  "trigger_cum_volume": fc.forming2.volume if fc.forming2 else None,
                                  "trigger_projected": _r(proj, 1), "setup_ratio": _r(setup_ratio),
                                  "trigger_ratio": _r(trig_ratio)})


def filter_i(fc: FilterContext) -> FilterResult:
    """Bullish structure: the last two confirmed swing highs and lows are rising."""
    f = fc.p.filters
    highs, lows = confirmed_pivots(fc.s2[-f.i_lookback:], f.i_pivot_strength)
    ok = len(highs) >= 2 and len(lows) >= 2 and highs[-1][1] > highs[-2][1] and lows[-1][1] > lows[-2][1]
    if fc.rules.sign < 0:
        ok = len(highs) >= 2 and len(lows) >= 2 and highs[-1][1] < highs[-2][1] and lows[-1][1] < lows[-2][1]
    return FilterResult("I", ok, {"last_highs": [_r(h) for _, h in highs[-2:]], "last_lows": [_r(l) for _, l in lows[-2:]]})


def filter_j(fc: FilterContext) -> FilterResult:
    """Spread, depth, recent volume, expected slippage and charges vs risk.
    (Broker/risk-engine safety checks always run regardless of this filter.)"""
    f, t, inst = fc.p.filters, fc.tick, fc.instrument
    d: dict = {}
    ok = True
    if t is None or t.bid is None or t.ask is None or t.bid <= 0:
        return FilterResult("J", False, {"reason": "no bid/ask"})
    spread = t.ask - t.bid
    mid = (t.ask + t.bid) / 2
    d["spread"] = _r(spread)
    d["spread_pct"] = _r(spread / mid * 100)
    d["spread_ticks"] = round(spread / inst.tick_size)
    ok &= d["spread_pct"] <= f.j_max_spread_pct and d["spread_ticks"] <= f.j_max_spread_ticks
    d["ask_qty"] = t.ask_qty
    ok &= t.ask_qty is not None and t.ask_qty >= f.j_min_depth_multiple * fc.quantity
    avg = fc.s2[-1].vol_sma20 if fc.s2 else None
    d["avg_volume"] = _r(avg, 1)
    ok &= avg is not None and avg >= f.j_min_avg_volume
    risk = fc.risk
    d["slippage_r"] = _r((spread / 2) / risk) if risk > 0 else None
    ok &= risk > 0 and (spread / 2) / risk <= f.j_max_slippage_r
    if fc.charges is not None and risk > 0:
        target = fc.entry_price + fc.rules.sign * 3 * risk
        chg = round_trip_charges(inst, Side.BUY if fc.rules.sign > 0 else Side.SELL, fc.quantity,
                                 fc.entry_price, target, fc.charges).total
        d["charges_r"] = _r(chg / (risk * fc.quantity))
        ok &= d["charges_r"] <= f.j_max_charges_r
    return FilterResult("J", bool(ok), d)


FILTERS = {"A": filter_a, "B": filter_b, "C": filter_c, "D": filter_d, "E": filter_e,
           "F": filter_f, "G": filter_g, "H": filter_h, "I": filter_i, "J": filter_j}


def evaluate_all(fc: FilterContext) -> dict[str, FilterResult]:
    out = {}
    for code, fn in FILTERS.items():
        try:
            out[code] = fn(fc)
        except Exception as exc:  # a filter that cannot be evaluated fails closed
            out[code] = FilterResult(code, False, {"error": repr(exc)})
    return out


def setup_metrics(fc: FilterContext) -> dict:
    """Descriptive numbers for the journal, independent of which filters are on."""
    c = fc.s2[-1]
    return {
        "setup_sma_distance": _r(sma_distance(fc.setup, fc.setup.sma20)),
        "setup_range_atr": _r(fc.setup.range / fc.setup.atr if fc.setup.atr else None),
        "ma_separation_atr": _r((c.sma20 - c.sma200) / c.atr if c.atr else None),
        "sma20_slope": _r(c.sma20 - fc.s2[-2].sma20 if len(fc.s2) >= 2 else None),
        "sma200_slope": _r(c.sma200 - fc.s2[-2].sma200 if len(fc.s2) >= 2 and fc.s2[-2].sma200 else None),
        "vwap": _r(c.vwap),
        "vwap_slope": _r(c.vwap - fc.s2[-2].vwap if len(fc.s2) >= 2 and fc.s2[-2].vwap and c.vwap else None),
    }
