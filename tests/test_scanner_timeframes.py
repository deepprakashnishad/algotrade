"""Scanner kinds on candles other than daily: the same candles give the same value on every timeframe.

A sequence of candles is laid out once as days and once as 15-minute, 30-minute or hourly candles
of synthetic sessions (see test_consolidation_timeframes); a kind must not care which.
"""
from __future__ import annotations

import math
from datetime import datetime

import pytest

from algotrade.clock import IST
from algotrade.scanners import kinds
from algotrade.scanners.kinds import KINDS, Market, Stock
from algotrade.scanners.pipeline import Step

from .test_consolidation_timeframes import DAY, K, daily, intraday, padded

ON_CANDLES = [k for k in KINDS if any(p.name == "timeframe" for p in KINDS[k].params) and k not in ("consolidation", "market_structure", "wave_pullback", "failed_breakout")]
OF_THE_DAY = ("price", "change", "gap", "relative_volume", "gap_retention", "volatility_expansion", "opening_range_breakout", "turnover", "liquidity")


def wave(n=150):
    """A trend with swings, so that every indicator has something to measure."""
    out, last = [], 1000.0
    for i in range(n):
        o = last
        cl = 1000 + i * 0.8 + 25 * math.sin(i / 4) + 7 * math.sin(i * 1.7)
        out.append((round(o, 2), round(max(o, cl) + 3 + (i % 5), 2), round(min(o, cl) - 2 - (i % 3), 2), round(cl, 2)))
        last = cl
    return out


def settings(kind: str, timeframe: str) -> dict:
    extra = {"atr": {"min": 0}, "rsi": {"min": 0, "max": 100}, "adx": {"min": 0}}.get(kind, {})
    return KINDS[kind].clean({"timeframe": timeframe, **extra})


def test_the_kinds_that_work_on_candles_offer_every_timeframe_and_the_others_none():
    assert set(ON_CANDLES) == {"sma", "rsi", "adx", "atr", "extreme", "narrow_range", "inside_day", "wide_range", "sma_slope",
                               "adx_slope", "level_breakout"}
    for k in ON_CANDLES:
        p = next(p for p in KINDS[k].params if p.name == "timeframe")
        assert p.default == "1d" and [c for c, _ in p.choices] == ["2m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"]
    for k in OF_THE_DAY:  # about the trading day itself: a timeframe would mean nothing
        assert all(p.name != "timeframe" for p in KINDS[k].params)


@pytest.mark.parametrize("tf", K)
@pytest.mark.parametrize("kind", ON_CANDLES)
def test_the_same_candles_give_the_same_value_on_every_timeframe(kind, tf):
    bars = padded(wave(), DAY // K[tf])
    want = KINDS[kind].measure(daily(bars), settings(kind, "1d"))
    got = KINDS[kind].measure(intraday(bars, tf), settings(kind, tf))
    assert want is not None
    assert got == pytest.approx(want)


@pytest.mark.parametrize("kind", ON_CANDLES)
def test_a_scanner_saved_without_a_timeframe_is_daily(kind):
    saved = {p.name: p.default for p in KINDS[kind].params if p.name != "timeframe"} | {"min": 0} if any(
        p.name == "min" for p in KINDS[kind].params) else {p.name: p.default for p in KINDS[kind].params if p.name != "timeframe"}
    step = Step.of({"id": "a", "name": "a", "kind": kind, "params": saved})
    assert step.params["timeframe"] == "1d"
    assert "candles" not in step.rule  # its rule reads as before


def test_hourly_values_come_from_hourly_candles():
    bars = padded(wave(), 6)
    s = intraday(bars, "1h")
    hourly = KINDS["atr"].measure(s, settings("atr", "1h"))
    ranges = [max(b[1], a[3]) - min(b[2], a[3]) for a, b in zip(bars[-15:], bars[-14:])]
    assert hourly == pytest.approx(sum(ranges) / 14 / bars[-1][3] * 100)
    days = KINDS["atr"].measure(intraday(bars, "1h"), KINDS["atr"].clean({"timeframe": "1d", "min": 0, "days": 5}))
    assert days is not None and days != pytest.approx(KINDS["atr"].measure(intraday(bars, "1h"), KINDS["atr"].clean({"timeframe": "1h", "min": 0, "days": 5})))


def test_a_level_leaves_out_the_candle_the_price_belongs_to():
    bars = padded(wave(), 6)
    # 11:15: the 10:15 candle has ended and holds the last price, so the level is of the candles before it
    s = intraday(bars, "1h", upto=8)
    p = KINDS["extreme"].clean({"timeframe": "1h", "days": 3})
    before = bars[-8:-5]  # the three candles before 10:15 (the day's last two were cut away by upto)
    level = max(b[1] for b in before)
    assert KINDS["extreme"].measure(s, p) == pytest.approx((s.price / level - 1) * 100)
    # 11:30: the 11:15 candle is forming and holds the price; the 10:15 one is now an earlier candle
    s = intraday(bars, "1h", upto=9)
    level = max(b[1] for b in bars[-7:-4])
    assert KINDS["extreme"].measure(s, p) == pytest.approx((s.price / level - 1) * 100)


def test_an_unfinished_candle_is_not_the_last_completed_one():
    bars = padded(wave(), 6)
    p = KINDS["inside_day"].clean({"timeframe": "1h"})
    whole = KINDS["inside_day"].measure(intraday(bars, "1h", upto=8), p)
    assert KINDS["inside_day"].measure(intraday(bars, "1h", upto=11), p) == whole  # 12:00: the 11:15 candle is not over


@pytest.mark.parametrize("kind", ON_CANDLES)
@pytest.mark.parametrize("tf", ["15m", "1h", "1w"])
def test_later_candles_change_nothing_on_any_timeframe(kind, tf):
    bars = padded(wave(), 24)
    full = intraday(bars, "15m")
    p = settings(kind, tf)
    for upto in (5, 13):
        today = full.days[full.date]
        as_of = datetime.fromisoformat(f"{full.date}T{(555 + 15 * upto) // 60:02d}:{(555 + 15 * upto) % 60:02d}").replace(tzinfo=IST)
        early = Stock("X", {**full.days, full.date: {q: c for q, c in today.items() if q < upto}}, full.index, full.date, upto, market=Market(as_of))
        late = Stock("X", full.days, full.index, full.date, upto, market=Market(as_of))
        assert KINDS[kind].measure(early, p) == KINDS[kind].measure(late, p)


def test_market_structure_has_weekly_candles():
    bars = padded(wave(400), 6)
    s = intraday(bars, "1h")
    weeks = kinds.candles(s, "week", 5)
    assert len(weeks) == 5 and all(w.start.weekday() == 0 or w.start.date().isoformat() == min(s.days) for w in weeks[1:])
    assert all(a.start < b.start for a, b in zip(weeks, weeks[1:]))
    assert KINDS["market_structure"].clean({"timeframe": "week"})["timeframe"] == "week"


def test_failed_breakout_can_react_on_30_minute_and_hourly_candles():
    from .test_simple_scanners import BACK, IN, OUT, closes, result
    held = (IN, OUT, OUT, OUT, OUT, BACK)  # above yesterday's high for four 15-minute candles, then back
    assert result("failed_breakout", closes(*held))[0] == 0  # 15 minutes: back after 4 candles, more than 3
    assert result("failed_breakout", closes(*held), timeframe="30")[0] == -1  # 30 minutes: back 2 candles later
    assert result("failed_breakout", closes(IN, OUT, IN, BACK), timeframe="60")[0] == -1  # one hourly candle, above and back
    assert result("failed_breakout", closes(IN, IN, OUT, BACK, IN), timeframe="60")[0] == -1
    assert result("failed_breakout", closes(IN, IN, IN, OUT, BACK), timeframe="30")[0] == 0  # 10:15-10:45 isn't over yet
