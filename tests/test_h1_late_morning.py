"""The frozen rule of research/h1_late_morning, on made-up prices: no look-ahead, costs, statistics."""

import importlib.util
import random
from datetime import date, timedelta
from pathlib import Path

import pytest

from algotrade.config import ChargesConfig
from algotrade.execution.charges import round_trip_charges
from algotrade.models import Instrument, InstrumentType, Side

spec = importlib.util.spec_from_file_location(
    "h1_rule", Path(__file__).parent.parent / "research" / "h1_late_morning" / "rule.py")
rule = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rule)


def prices(seed, n=330):
    rng, out, p, d = random.Random(seed), {}, 1000.0, date(2016, 1, 1)
    for _ in range(n):
        wild, day = rng.choice([1, 1, 1, 4]), {}
        p *= 1 + rng.gauss(0, .004) * wild
        for q in range(25):
            o, p = p, p * (1 + rng.gauss(0, .0015) * wild)
            day[q] = (o, max(o, p) * 1.0005, min(o, p) * .9995, p, rng.uniform(50, 150) * wild)
        out[d.isoformat()] = day
        d += timedelta(days=1)
    return out


@pytest.fixture(scope="module")
def market():
    index, stock = prices(1), prices(2)
    return stock, index, rule.signals("X", stock, index, rule.History(index))


def test_it_trades_only_with_five_conditions_and_a_strong_move(market):
    rows = market[2]
    assert any(r["side"] for r in rows) and len(rows) == 330 - 61 - 100
    for r in rows:
        assert r["count"] == sum(r["true"]) and (r["side"] != 0) == (r["count"] >= 5 and r["strong"])
        day = market[0][r["date"]]
        assert (r["entry"], r["exit"]) == (day[8][0], day[22][3])
        assert r["side"] == 0 or (r["side"] > 0) == (day[7][3] > day[0][0])


def test_nothing_after_11_15_changes_a_decision(market):
    stock, index, rows = market
    pick = [r for r in rows if r["side"]][3]
    cut = lambda days: {d: {q: c for q, c in v.items() if d < pick["date"] or q < 8} for d, v in days.items() if d <= pick["date"]}
    a, b = cut(stock), cut(index)
    a[pick["date"]][8] = (1.0, 1.0, 1.0, 1.0, 1.0)  # an absurd entry candle
    (last,) = [r for r in rule.signals("X", a, b, rule.History(b)) if r["date"] == pick["date"]]
    assert (last["side"], last["true"]) == (pick["side"], pick["true"])
    assert last["short_day"] and last["exit"] == 1.0, "a day that ended early is kept"


def test_current_fees_are_those_of_the_app():
    inst = Instrument(1, "X", "NSE", InstrumentType.EQ, 1, 0.05)
    for side, first in ((1, Side.BUY), (-1, Side.SELL)):
        for value in (20000, 500000):
            r = rule.net({"entry": 100.0, "exit": 101.0}, side, order=value, spread="none")
            want = round_trip_charges(inst, first, value // 100, 100.0, 101.0, ChargesConfig()).total / value * 1e4
            assert r["charges"] == pytest.approx(want, rel=1e-9) and r["gross"] == pytest.approx(100 * side)


def test_spread_worsens_both_sides_and_has_a_floor_of_one_tick():
    for side in (1, -1):
        assert rule.net({"entry": 1000.0, "exit": 1000.0}, side)["spread"] == pytest.approx(4, abs=.01)
        assert rule.net({"entry": 100.0, "exit": 100.0}, side)["spread"] == pytest.approx(10, abs=.02)
        assert rule.net({"entry": 100.0, "exit": 100.0}, side, spread="stress")["spread"] == pytest.approx(20, abs=.05)


def test_old_fees_by_date():
    s = rule.schedule
    assert s("2020-03-31")["brokerage"] == .0001 and s("2020-04-01")["brokerage"] == .0003
    assert [s(d)["tax"] for d in ("2015-10-01", "2015-11-15", "2016-06-01", "2017-07-01")] == [.14, .145, .15, .18]
    assert [round(s(d)["sebi"] * 1e7) for d in ("2017-03-31", "2017-04-01", "2019-04-01", "2020-06-01", "2021-04-01")] == [20, 15, 10, 5, 10]


def test_ranges_are_wider_when_trades_of_a_day_move_together():
    rng, days = random.Random(5), [f"d{i:03}" for i in range(300)]
    common = {d: rng.gauss(0, 10) for d in days}
    values = [(common[d], d, s) for d in days for s in "abcde"]
    alone = [(rng.gauss(0, 10), d, s) for d in days for s in "abcde"]
    wide, narrow = (rule.interval(*map(list, zip(*v)), days) for v in (values, alone))
    assert wide["high"] - wide["low"] > 1.7 * (narrow["high"] - narrow["low"])
    assert wide["lower"] <= wide["mean"] - 1.645 * wide["se_day"]


def test_random_benchmark_uses_other_days_of_the_stock():
    rows = {"X": [{"symbol": "X", "date": f"d{i:03}", "count": i % 4, "side": int(i == 50), "entry": 100.0,
                   "exit": 101.0 if i % 4 == 2 else 90.0} for i in range(101)]}
    assert rule.matched_random(rows, [rows["X"][50]]) == [pytest.approx(100)], "days with the same number of conditions"


def test_coin_flip():
    up = [{"date": f"d{i}", "side": 1, "entry": 100.0, "exit": 101.0} for i in range(30)]
    mixed = [{**t, "exit": 101.0 if i % 2 else 99.0} for i, t in enumerate(up)]
    assert rule.coin_flip(up, 500) < .01 < .3 < rule.coin_flip(mixed, 500)
