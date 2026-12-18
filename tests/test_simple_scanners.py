"""Narrow, inside and wide days, slopes, gap kept, volatility expansion and breakouts on made-up prices."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from algotrade.clock import IST
from algotrade.indicators import WilderDMI
from algotrade.scanners.kinds import KINDS, RANKS, Market, Stock, candles, pivots, text

DATES = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(200)]


def day(high, low, close=None, open_=None, candles=25):
    close = (high + low) / 2 if close is None else close
    return {q: (close if open_ is None or q else open_, high, low, close, 100) for q in range(candles)}


def stock(past, today, upto=8, now=None) -> Stock:
    d = DATES[len(past)]
    market = now and Market(datetime.fromisoformat(f"{d}T{now}").replace(tzinfo=IST))
    return Stock("X", {**dict(zip(DATES, past)), d: today}, {}, d, upto, market=market)


def result(kind, s, **params):
    k = KINDS[kind]
    p = k.clean(params)
    x = k.measure(s, p)
    assert x is None or (text(k, x, p) and k.rule(p))
    return x, x is not None and bool(k.passes(x, p))


def heights(*ranges):
    return [day(100 + r, 100) for r in ranges]


NOW = day(150, 50)  # an unfinished, very wide day


@pytest.mark.parametrize("kind, params, past, want, passed", [
    ("narrow_range", {"days": 4}, heights(1, 5, 4, 8, 2), 50, True),  # the day with 1 is the fifth
    ("narrow_range", {"days": 5}, heights(1, 5, 4, 8, 2), 200, False),
    ("narrow_range", {"days": 4}, heights(5, 2, 8, 2), 100, False),   # equal is not narrower
    ("narrow_range", {}, heights(*[5] * 6), None, False),
    ("narrow_range", {"days": 2}, heights(0, 1), None, False),
    ("inside_day", {}, [day(110, 100), day(109, 101)], 1, True),
    ("inside_day", {}, [day(110, 100), day(110, 101)], 1, True),
    ("inside_day", {}, [day(110, 100), day(110, 100)], 0, False),
    ("inside_day", {}, [day(110, 100), day(111, 101)], 0, False),
    ("inside_day", {}, [day(110, 100)], None, False),
    ("wide_range", {"days": 4}, heights(9, 1, 3, 1, 3, 3), 1.5, True),
    ("wide_range", {"days": 4}, heights(1, 3, 1, 3, 2.9), 1.45, False),
    ("wide_range", {"days": 4}, heights(1, 3, 1, 3), None, False),
    ("wide_range", {"days": 2}, heights(0, 0, 3), None, False),
    ("sma_slope", {"days": 2, "back": 2, "min": 10}, [day(c, c) for c in (50, 90, 110, 100, 130)], 15, True),
    ("sma_slope", {"days": 2, "back": 2, "max": -1}, [day(c, c) for c in (110, 90, 80, 100)], -10, True),
    ("sma_slope", {"days": 2, "back": 2, "min": 0}, [day(c, c) for c in (110, 90, 80, 100)], -10, False),
    ("sma_slope", {}, [day(c, c) for c in range(100, 122)], None, False)])
def test_completed_days(kind, params, past, want, passed):
    x, ok = result(kind, stock(past, NOW), **params)
    assert x == (want if want is None else pytest.approx(want)) and ok is passed


def test_today_counts_as_completed_only_after_the_close():
    past, today = heights(5, 4, 3), day(101, 100)
    assert result("narrow_range", stock(past, today, 24, "15:20"), days=3) == (75, True)
    assert result("narrow_range", stock(past, today, 25, "15:30"), days=3)[0] == pytest.approx(100 / 3)


def test_adx_slope_is_the_difference_of_two_adx_values_and_needs_the_usual_warm_up():
    past = [day(100 + i % 7 + i * .3, 98 + i % 5 + i * .3) for i in range(80)]
    dmi = WilderDMI(14)
    values = [dmi.update(*(c := d[0])[1:4])[0] for d in past]
    x, ok = result("adx_slope", stock(past, NOW), min=-100)
    assert x == pytest.approx(values[-1] - values[-4]) and x != 0 and ok
    assert not result("adx_slope", stock(past, NOW), min=100)[1]
    assert result("adx_slope", stock(past[:73], NOW))[0] is not None
    assert result("adx_slope", stock(past[:72], NOW)) == (None, False)


@pytest.mark.parametrize("open_, price, params, want, passed", [
    (102, 102, {"min": 100}, 100, True), (102, 103, {"min": 100}, 150, True), (102, 101, {"min": 60}, 50, False),
    (98, 97, {"min": 100}, 150, True), (98, 99, {"max": 50}, 50, True), (98, 101, {"max": 0}, -50, True), (102, 100, {}, 0, True),
    (100.5, 100.5, {}, 100, True), (100.4, 101, {}, None, False), (100, 101, {"min_gap": 0}, None, False),
    (102, 103, {"side": "up"}, 150, True), (102, 103, {"side": "down"}, None, False), (98, 97, {"side": "up"}, None, False)])
def test_gap_retention(open_, price, params, want, passed):
    x, ok = result("gap_retention", stock([day(105, 95, 100)], day(110, 90, price, open_)), **params)
    assert x == (want if want is None else pytest.approx(want)) and ok is passed


def test_volatility_expansion_compares_the_same_time_of_day():
    # 2 wide until the eighth candle and 20 wide afterwards
    past = [day(101, 99, candles=8) | {q: (100, 110, 90, 100, 1) for q in range(8, 25)} for _ in range(3)]
    today = day(101.5, 98.5, candles=8) | {q: (100, 200, 10, 100, 1) for q in range(8, 25)}  # later candles must not count
    assert result("volatility_expansion", stock(past, today), days=3) == (1.5, True)
    assert not result("volatility_expansion", stock(past, today), days=3, min=1.6)[1]
    assert result("volatility_expansion", stock(past, today), days=4) == (None, False)
    assert result("volatility_expansion", stock([day(100, 100)] * 3, today), days=3) == (None, False)


@pytest.mark.parametrize("price, params, want, passed", [
    (121, {}, 10, True), (110, {}, 0, False), (121, {"min": 10}, 10, True), (121, {"min": 10.1}, 10, False),
    (121, {"days": 2}, (121 / 120 - 1) * 100, True), (119, {"days": 2}, (119 / 120 - 1) * 100, False),
    (81, {"side": "bearish"}, -10, True), (90, {"side": "bearish"}, 0, False), (81, {"side": "bearish", "min": 10.1}, -10, False),
    (121, {"side": "bearish"}, (121 / 90 - 1) * 100, False), (121, {"days": 3}, None, False)])
def test_level_breakout(price, params, want, passed):
    x, ok = result("level_breakout", stock([day(120, 80), day(110, 90)], day(200, 10, price)), **params)
    assert x == (want if want is None else pytest.approx(want)) and ok is passed


def test_opening_range_breakout():
    def s(price, upto, **changes):
        return stock([day(500, 1)], {0: (100, 110, 90, 100, 1), 1: (100, 120, 80, 100, 1), 2: (100, 300, 5, price, 1)} | changes.get("more", {}), upto)
    x, ok = result("opening_range_breakout", s(121, 3))
    assert x == pytest.approx(10) and ok
    assert result("opening_range_breakout", s(121, 3), minutes=30)[0] == pytest.approx((121 / 120 - 1) * 100)
    assert result("opening_range_breakout", s(119, 3), minutes=30)[1] is False
    assert result("opening_range_breakout", s(110, 3)) == (0, False)
    assert result("opening_range_breakout", s(81, 3), side="bearish", min=10)[1] and not result("opening_range_breakout", s(81, 3), side="bearish", min=10.1)[1]
    assert result("opening_range_breakout", s(121, 1), minutes=30) == (None, False)  # not over yet
    gone = s(121, 3)
    del gone.today[0]
    assert result("opening_range_breakout", gone) == (None, False)


def closes(*candles):
    """(high, low, close) per 15-minute candle; yesterday was 100 to 110."""
    return stock([day(110, 100)], {q: (105, *c, 1) for q, c in enumerate(candles)}, len(candles))


IN, OUT, BACK = (106, 104, 105), (112, 109, 111), (111, 108, 109)  # inside, above the high, closed below it again
UNDER, UP = (101, 98, 99), (102, 99, 101)                          # below the low, closed above it again


@pytest.mark.parametrize("candles, params, want", [
    ([IN, BACK], {}, -1), ([IN, OUT, OUT, BACK], {}, -1), ([IN, UP], {}, 1), ([IN, UNDER, UP], {}, 1),
    ([IN, OUT, OUT, OUT], {}, 0),                                    # it holds
    ([OUT] * 4 + [BACK], {}, 0), ([OUT] * 4 + [BACK], {"within": 4}, -1),  # it held for longer than allowed
    ([BACK] + [IN] * 3, {}, -1), ([BACK] + [IN] * 4, {}, 0),         # expired
    ([BACK, UP], {}, 1), ([UP, BACK], {}, -1), ([BACK, UP], {"side": "bullish"}, -1), ([BACK], {"side": "bearish"}, 0),
    ([(111, 99, 105)], {}, 0),                                       # both at once
    ([(110.05, 108, 109)], {}, 0), ([(110.05, 108, 109)], {"min": 0}, -1), ([(110, 108, 109)], {"min": 0}, 0),
    ([BACK], {"days": 2}, None)])
def test_failed_breakout(candles, params, want):
    assert result("failed_breakout", closes(*candles), **params) == (want, bool(want))


def test_failed_breakout_needs_every_candle_and_ignores_later_ones():
    s = closes(IN, OUT, IN)
    del s.today[1]
    assert result("failed_breakout", s) == (None, False)
    assert result("failed_breakout", stock([day(110, 100)], {0: (105, *IN, 1), 1: (105, *BACK, 1)}, 1)) == (0, False)


def path(*points):
    """(high, low, close) of candles that go from point to point in steps of 2, one around each."""
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        out += range(a + (2 if b > a else -2), b + (1 if b > a else -1), 2 if b > a else -2)
    return [(c + 1, c - 1, c) for c in out]


RISING, FALLING = (100, 110, 104, 116, 108, 114), (116, 106, 112, 100, 108, 102)


@pytest.mark.parametrize("points, want", [
    (RISING, 1), (FALLING, -1), ((100, 110, 104, 116, 100, 106), 0), ((110, 120, 110, 120, 110, 116), 0),
    ((100, 110, 104, 116), None), ((100, 160), None)])
def test_market_structure(points, want):
    s = stock([day(*c) for c in path(*points)], NOW)
    assert result("market_structure", s) == (want, want == 1)
    if want is not None:
        assert result("market_structure", s, structure={1: "bullish", -1: "bearish", 0: "neutral"}[want])[1]


def test_a_swing_counts_only_after_its_right_candles_have_completed():
    bars = [day(*c) for c in path(*RISING)]
    last = next(i for i, b in reversed(list(enumerate(bars))) if b[0][3] == 108)  # the second swing low
    assert result("market_structure", stock(bars[:last + 2], bars[last + 2]))[0] is None  # its second candle is today, unfinished
    assert result("market_structure", stock(bars[:last + 3], NOW))[0] == 1
    assert result("market_structure", stock(bars[:last + 3], NOW), right=3)[0] is None


@pytest.mark.parametrize("minutes", [15, 30, 60])
def test_market_structure_on_intraday_candles(minutes):
    n, slots = minutes // 15, [c for c in path(*RISING) for _ in range(minutes // 15)]
    days = [{q: (c[2], *c, 1) for q, c in enumerate(slots[i:i + 24])} for i in range(0, len(slots), 24)]
    upto = len(days[-1])
    done = stock(days[:-1], days[-1], upto)
    assert result("market_structure", done, timeframe=str(minutes)) == (1, True)
    assert len(candles(done, str(minutes), 250)) == len(slots) // n
    if n > 1:  # the last candle is still forming
        assert len(candles(stock(days[:-1], days[-1], upto - 1), str(minutes), 250)) == len(slots) // n - 1


def wave(points, mirror=False, **params):
    """Impulse from 103 to 117 in 6 candles. A volume of 100 a slot until its end, then 50."""
    bars = [day(*((200 - l, 200 - h, 200 - c) if mirror else (h, l, c))) for h, l, c in path(106, *points)]
    top = max(i for i, b in enumerate(bars) if b[0][3] == (84 if mirror else 116))
    bars = [{q: (*c[:4], c[4] if i <= top else 50) for q, c in b.items()} for i, b in enumerate(bars)]
    k, s = KINDS["wave_pullback"], stock(bars, NOW)
    p = k.clean(params)
    x = k.measure(s, p)
    assert x is None or (text(k, x, p) and k.rule(p))
    return x and (x["value"], k.passes(x, p))


SETUP = (100, 110, 104, 116, 112)  # low of the pullback 111, two candles after the high of 117: 6 of 14


@pytest.mark.parametrize("mirror", [False, True])
def test_wave_pullback(mirror):
    depth = pytest.approx(600 / 14, abs=1e-5)
    side, other = ("bearish", "bullish") if mirror else ("bullish", "bearish")
    assert wave(SETUP, mirror) == wave(SETUP, mirror, side=side) == (depth, True)
    assert wave(SETUP, mirror, side=other) == (None, False)
    assert wave(SETUP, mirror, max_depth=40) == wave(SETUP, mirror, min_depth=43) == (depth, False)
    assert wave(SETUP, mirror, metric="speed", max_speed=1.3) == (pytest.approx((6 / 2) / (14 / 6), abs=1e-5), True)
    assert wave(SETUP, mirror, max_speed=1.2) == (depth, False)
    assert wave(SETUP, mirror, metric="volume", max_volume=.5) == (.5, True) and wave(SETUP, mirror, max_volume=.4)[1] is False
    assert wave((*SETUP, 116), mirror) == (depth, True)                     # the pullback low is a confirmed swing now
    assert wave((*SETUP, 118), mirror) == (None, False)                     # beyond the end of the impulse
    assert wave((100, 110, 104, 116, 102), mirror) == (None, False)         # below its start
    assert wave((100, 110, 104, 116, 114), mirror) is None                  # the high is not confirmed yet
    assert wave((100, 116, 112), mirror) is None
    assert wave((100, 120, 104, 116, 112), mirror, side=side) == (None, False)  # no higher high


def test_wave_pullback_without_volume():
    bars = [{q: (*c[:4], 0) for q, c in day(*b).items()} for b in path(106, *SETUP)]
    k, s = KINDS["wave_pullback"], stock(bars, NOW)
    assert k.measure(s, k.clean({}))["passed"]
    assert k.measure(s, k.clean({"metric": "volume"})) is None and k.measure(s, k.clean({"max_volume": 1})) is None


def test_equal_highs_and_candles_that_are_both_make_no_swing():
    flat = [(5, 4, 4)] * 2
    for middle in ([(9, 4, 5), (9, 4, 5)], [(9, 1, 5)]):
        assert pivots(stock([day(*c) for c in (*flat, *middle, *flat)], NOW), "day", 2, 2, 100) == []


@pytest.mark.parametrize("kind, params", [
    ("wave_pullback", {"min_depth": 60}), ("wave_pullback", {"max_speed": -1}), ("market_structure", {"timeframe": "7"}), ("market_structure", {"right": 0}), ("failed_breakout", {"timeframe": "7"}), ("narrow_range", {"days": 1}), ("level_breakout", {"days": 0}), ("level_breakout", {"min": -1}), ("opening_range_breakout", {"minutes": 20}),
    ("sma_slope", {"min": 2, "max": 1}), ("adx_slope", {"back": 0}), ("gap_retention", {"side": "left"})])
def test_refused_settings(kind, params):
    with pytest.raises(ValueError):
        KINDS[kind].clean(params)


def test_ranking_by_atr_is_the_atr_scanner_with_14_days():
    s = stock([day(101 + i % 3, 99) for i in range(20)], NOW)
    assert KINDS["top"].measure(s, KINDS["top"].clean({"by": "atr"})) == KINDS["atr"].measure(s, {"days": 14}) is not None
    assert "atr" in RANKS
