"""trend-pullback-v1: indicators, structure, filters, state machine, orders, research variants.
Hand-drawn or synthetic prices only; nothing here says anything about profit."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta

import pytest

from algotrade import __main__
from algotrade.app import plan_strategies
from algotrade.clock import IST
from algotrade.config import load_config
from algotrade.indicators import RSI
from algotrade.journal import StrategyDB
from algotrade.market_sessions import MarketSessions
from algotrade.models import Candle, Direction
from algotrade.strategies.trend_pullback import TrendPullbackStrategy, research, rules
from algotrade.strategies.trend_pullback.params import ADX_MODES, TrendPullbackParams, variants
from algotrade.strategies.trend_pullback.rules import Bar, Frame
from algotrade.strategies.trend_pullback.structure import HIGH, LOW, Swings, find_turn, last_impulse
from algotrade.strategy.instances import replay_instance
from algotrade.strategy_replay import run_strategy_replay
from algotrade.timeframes import DEFAULT_PROFILES

from .conftest import RELIANCE, Harness, ist, make_cfg
from .strategy_fixtures import minute_candles, trading_days
from .test_strategy_replay import OTHER, STOCK

P = TrendPullbackParams()
DAY = date(2026, 12, 16)
MIRROR = 1200.0
V1 = variants([])["V1"]["params"]
RETEST = variants([])["F-retest"]["params"]

# The setup all order tests use. Long: from 1196 up to 1216, back to 1210 (30%), then 1213 and a
# higher low at 1211. The 5m candle ending 11:40 closes above 1213.
SETUP = [("09:15", 1200), ("09:45", 1196), ("10:45", 1216), ("11:05", 1210), ("11:15", 1213), ("11:25", 1211)]
RETESTED = [*SETUP, ("11:45", 1214.5), ("11:55", 1212.5), ("12:40", 1226), ("15:30", 1226)]
RUNS_AWAY = [*SETUP, ("11:45", 1214.5), ("12:40", 1226), ("15:30", 1226)]


# ------------------------------------------------------------------ prices
def path(points, day=DAY, token=7, mirror=False) -> list[Candle]:
    """1-minute bars along straight lines between (time, price) points."""
    pts = [(datetime.combine(day, datetime.strptime(t, "%H:%M").time(), IST), p) for t, p in points]
    out = []
    for (a, x), (b, y) in zip(pts, pts[1:]):
        n = int((b - a).total_seconds() // 60)
        for i in range(n):
            o, c = (x + (y - x) * k / n for k in (i, i + 1))
            if mirror:
                o, c = 2 * MIRROR - o, 2 * MIRROR - c
            o, c = round(o, 2), round(c, 2)
            out.append(Candle(token, 1, a + timedelta(minutes=i), o, max(o, c), min(o, c), c, 1000, True))
    return out


def rising_days(token=7, mirror=False, n=20) -> list[Candle]:
    """An uptrend to 1200: every day dips, then closes 10 higher."""
    out = []
    for i, d in enumerate(trading_days(DAY, n)):
        x = 1200 - 10 * (n - i)
        out += path([("09:15", x), ("10:00", x - 3), ("11:30", x + 6), ("12:15", x + 2), ("14:00", x + 9),
                     ("14:30", x + 5), ("15:30", x + 10)], d, token, mirror)
    return out


def run(points, over=None, mirror=False, profile="intraday", gate=None, profiles=None, history=20, db=None, **kw):
    data = {"ABC": rising_days(mirror=mirror, n=history) + path(points, mirror=mirror)}
    return run_data(data, over, profile, gate, profiles, db, **kw)


def run_data(data, over=None, profile="intraday", gate=None, profiles=None, db=None, **kw):
    inst = replay_instance({"name": "tp", "params": {**(V1 if over is None else over), "quantity": 1}},
                           TrendPullbackStrategy, profiles or DEFAULT_PROFILES, profile)
    db = db or StrategyDB(":memory:", "replay")
    extra = {"gate": gate} if gate else {}
    res = run_strategy_replay(TrendPullbackStrategy, inst, "trend-pullback-v1", make_cfg(paper={"slippage_ticks": 0}),
                              {"ABC": STOCK, "XYZ": OTHER}, data, db=db, trade_from=kw.pop("trade_from", DAY), **extra, **kw)
    db.flush()
    res.setups = [{**r, "reasons": json.loads(r["reasons"]), "details": json.loads(r["details"])}
                  for r in db.query("SELECT * FROM setups ORDER BY setup_start, token")]
    return res


def merged(*tables):
    out = {}
    for t in tables:
        out = __main__._merged(out, t)
    return out


def price(x, mirror):
    return pytest.approx(2 * MIRROR - x if mirror else x, abs=0.011)


def at(hhmm, day=DAY):
    return datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time(), IST)


both_ways = pytest.mark.parametrize("mirror", [False, True], ids=["long", "short"])


# --------------------------------------------------------------- indicators
def test_rsi_by_hand_and_warm_up():
    r = RSI(3)
    assert [r.update(x) for x in (10, 11, 10)] == [None] * 3, "one value is needed for each of the 3 changes"
    assert r.update(12) == pytest.approx(100 * 3 / 4)  # gains 1 + 2, losses 1
    assert r.update(11) == pytest.approx(100 * (1 * 2 / 3) / (1 * 2 / 3 + (1 / 3 * 2 + 1) / 3))
    flat = RSI(3)
    assert [flat.update(5) for _ in range(5)][-1] == 50


def test_rsi_matches_talib():
    talib, np = pytest.importorskip("talib"), pytest.importorskip("numpy")
    closes = [c.close for c in minute_candles(1, trading_days(DAY, 2))]
    r, ref = RSI(14), talib.RSI(np.array(closes, float), 14)
    for x, want in zip(closes, ref):
        got = r.update(x)
        assert (got is None) == np.isnan(want) and (got is None or got == pytest.approx(want, abs=1e-8))


def test_a_frame_uses_the_shared_indicators_and_ignores_old_candles():
    from algotrade.indicators import SMA, WilderDMI

    f, sma, dmi = Frame(P), SMA(20), WilderDMI(14)
    candles = minute_candles(1, trading_days(DAY, 1))[:80]
    for c in candles:
        want = (sma.update(c.close), *dmi.update(c.high, c.low, c.close))
        bar = f.update(c)
        assert (bar.sma, bar.adx, bar.pdi, bar.mdi, bar.atr) == want
    assert f.update(candles[10]) is None and f.count == 80


# ------------------------------------------------------------- trend and regime
def feats(**kw):
    """A strong, rising, bullish trend, unless something else is said."""
    return {"ready": True, "close": 105, "sma": 100, "atr": 2, "sma_slope": 0.5, "rsi": 60, "rsi_slope": 2, "adx": 30,
            "adx_slope": 1, "pdi": 30, "mdi": 10, "di_separation": 20, "di_crossovers": 0, **kw}


def test_trend_needs_price_and_slope_on_one_side():
    assert rules.trend(feats(), P) == (1, "")
    assert rules.trend(feats(close=95, sma_slope=-0.5), P) == (-1, "")
    assert rules.trend(feats(sma_slope=-0.5), P) == (0, "PRICE_AND_SMA_DISAGREE")
    assert rules.trend(feats(close=100), P)[0] == 0, "a close exactly on the average is no trend"
    assert rules.trend(feats(ready=False), P) == rules.trend({}, P) == (0, "INSUFFICIENT_DATA")


def test_a_flat_sma_is_rejected_only_with_the_slope_filter():
    flat = feats(sma_slope=0.0999)
    assert rules.trend(flat, P) == (0, "SMA_FLAT") and rules.trend(feats(sma_slope=0.10), P)[0] == 1
    assert rules.trend(flat, TrendPullbackParams.parse({"trend": {"slope_filter": False}}))[0] == 1


def test_the_dmi_direction_filter_can_be_switched_on():
    on = TrendPullbackParams.parse({"trend": {"dmi_direction_filter": True}})
    against = feats(pdi=10, mdi=30)
    assert rules.trend(against, P)[0] == 1 and rules.trend(against, on) == (0, "DMI_AGAINST_TREND")


@pytest.mark.parametrize("change, state", [
    ({}, rules.BULLISH), ({"pdi": 10, "mdi": 30}, rules.BEARISH),
    ({"adx_slope": -0.1}, rules.TRANSITION), ({"adx_slope": 0}, rules.TRANSITION),
    ({"di_crossovers": 3}, rules.TRANSITION), ({"di_crossovers": 2}, rules.BULLISH),
    ({"di_separation": 4.9}, rules.TRANSITION), ({"di_separation": 5}, rules.BULLISH),
    ({"adx": 20}, rules.TRANSITION),  # weak, but neither crossing nor narrow
    ({"adx": 15, "di_crossovers": 3}, rules.RANGE), ({"adx": 15, "di_separation": 2}, rules.RANGE),
    ({"ready": False}, rules.NO_DATA), ({"adx": None}, rules.NO_DATA), ({"di_crossovers": None}, rules.NO_DATA)])
def test_regimes(change, state):
    assert rules.regime(feats(**change), P) == state


def frame(*di):
    f = Frame(P)
    for i, (pdi, mdi) in enumerate(di):
        t = ist(9, 15) + timedelta(minutes=i)
        f.bars.append(Bar(t, t + timedelta(minutes=1), 1, 1, 1, 1, adx=20 + i, pdi=pdi, mdi=mdi, atr=1))
    return f


def test_di_crossovers_and_slopes():
    up, down, even = (30, 10), (10, 30), (20, 20)
    f = frame(up, down, up, up, even, up, down, down, down, down, down)
    assert rules.di_crossovers(f, 10) == 3, "equal values are not a change of sides"
    assert rules.di_crossovers(f, 4) == 0 and rules.di_crossovers(f, 11) is None
    assert rules.change(f, "adx", 3) == 3 and rules.change(f, "adx", 11) is None


# ---------------------------------------------------------- momentum and ADX modes
def three(**roles):
    return {r: feats(**roles.get(r, {})) for r in rules.ROLES}


def test_momentum_in_both_directions():
    assert all(rules.momentum(three(), 1, P).values())
    down = dict(rsi=40, rsi_slope=-2)
    assert all(rules.momentum(three(TREND=down, PULLBACK=down, EXECUTION=down), -1, P).values())
    assert rules.momentum(three(TREND={"rsi": 50}), 1, P)["trend_side"] is False
    assert rules.momentum(three(PULLBACK={"rsi_slope": 0}), 1, P)["pullback_moving"] is False
    assert rules.momentum(three(EXECUTION={"rsi": None, "rsi_slope": None}), 1, P)["execution_side"] is False
    weak = rules.momentum(three(TREND={"rsi_slope": -5}, PULLBACK={"rsi": 45}), 1, P)
    assert all(weak.values()), "only what the rules name counts"


FALL, WRONG = {"adx_slope": -1}, {"pdi": 10, "mdi": 30}


@pytest.mark.parametrize("roles, sign, satisfied", [
    ({}, 1, ADX_MODES),
    ({"EXECUTION": FALL}, 1, ("NONE", "HIGHER_ONLY", "TWO_OF_THREE")),
    ({"TREND": FALL}, 1, ("NONE", "TWO_OF_THREE")),
    ({"PULLBACK": FALL, "EXECUTION": FALL}, 1, ("NONE", "HIGHER_ONLY")),
    ({"TREND": FALL, "PULLBACK": FALL, "EXECUTION": FALL}, 1, ("NONE",)),
    ({"EXECUTION": WRONG}, 1, ("NONE", "HIGHER_ONLY", "TWO_OF_THREE", "ALL_THREE")),
    ({}, -1, ("NONE", "HIGHER_ONLY", "TWO_OF_THREE", "ALL_THREE")),  # rising ADX in the other direction
    ({"EXECUTION": {"adx_slope": None}}, 1, ("NONE", "HIGHER_ONLY", "TWO_OF_THREE"))])
def test_adx_modes(roles, sign, satisfied):
    got = rules.adx_modes(three(**roles), sign)
    assert tuple(m for m in ADX_MODES if got[m]) == tuple(satisfied)


# ------------------------------------------------------------------- structure
def swings(prices, left=2, right=2):
    """One bar per price; high and low are 0.1 away, unless a (low, high) pair is given."""
    s, t = Swings(left, right), ist(9, 15)
    for x in prices:
        lo, hi = x if isinstance(x, tuple) else (x - 0.1, x + 0.1)
        s.update(Bar(t, t + timedelta(minutes=5), (lo + hi) / 2, hi, lo, (lo + hi) / 2))
        t += timedelta(minutes=5)
    return s


def test_a_pivot_is_known_only_after_the_candles_to_its_right():
    up = [1, 2, 3, 4, 5, 4]
    assert not [p for p in swings(up).pivots if p.kind == HIGH]
    (p,) = [p for p in swings([*up, 3]).pivots if p.kind == HIGH]
    assert p.price == 5.1 and p.start == ist(9, 35) and p.confirmed == ist(9, 50)
    assert not swings([*up, 5.5]).pivots, "a higher candle to the right: no pivot"


def test_swings_alternate_and_are_labelled():
    s = swings([3, 2, 1, 2, 3, 4, 5, 4, 3, 4, 5, 6, 7, 6, 5, 4, 3.5, 4, 5, 6, 5, 4, 2, 3, 4])
    assert [(p.kind, p.label) for p in s.pivots] == [
        (LOW, ""), (HIGH, ""), (LOW, "HL"), (HIGH, "HH"), (LOW, "HL"), (HIGH, "LH"), (LOW, "LL")]


def test_equal_highs_are_decided_the_same_way_every_time():
    s = swings([3, 4, 5, 5, 4, 3])
    (p,) = [p for p in s.pivots if p.kind == HIGH]
    assert p.start == ist(9, 25), "the first of two equal highs"
    prices = [3, 4, 5, 4, 3, 4, 5, 4, 3, 4, 5]
    assert [p.label for p in swings(prices).pivots] == ["", "", "EH", "EL"], "neither higher nor lower"


def test_two_highs_without_a_low_between_keep_the_higher_one():
    s = Swings(1, 1)
    flat = lambda i, hi: Bar(ist(9, 15) + timedelta(minutes=i), ist(9, 16) + timedelta(minutes=i), 1, hi, 1, 1)
    for i, hi in enumerate([5, 6, 5, 7, 5, 6, 5]):  # the lows are all equal: no swing low
        s.update(flat(i, hi))
    assert [(p.kind, p.price) for p in s.pivots if p.kind == HIGH] == [(HIGH, 7)]


def test_a_candle_that_is_both_continues_the_alternation():
    s = swings([3, 2, 1, 2, 3, (0.5, 9), 3, 2.8])
    assert [p.kind for p in s.pivots] == [LOW] or [p.kind for p in s.pivots][-2:] in ([LOW, HIGH], [HIGH, LOW])
    kinds = [p.kind for p in s.pivots]
    assert all(a != b for a, b in zip(kinds, kinds[1:]))


def test_an_impulse_starts_at_a_higher_low():
    s = swings([3, 2, 1, 2, 3, 4, 5, 4, 3, 4, 5, 6, 7, 6, 5])
    imp = last_impulse(s.pivots, 1)
    assert (imp.start.price, imp.end.price) == (2.9, 7.1) and imp.depth(5.0) == pytest.approx(2.1 / 4.2)
    assert last_impulse(s.pivots[:2], 1) is None, "the first low has no label yet"
    assert last_impulse(s.pivots, -1) is None, "no lower high before that low"


@both_ways
def test_the_turn_needs_a_low_a_high_and_a_higher_low(mirror):
    sign = -1 if mirror else 1
    flip = lambda xs: [10 - x for x in xs] if mirror else xs
    down_up = [7, 6, 5, 4, 5, 6, 5.5, 5, 5.6, 6.2]
    s = swings(flip(down_up))
    worst = 10 - 3.9 if mirror else 3.9
    turn = find_turn(s.pivots, sign, ist(9, 15), worst)
    assert [round(abs((10 if mirror else 0) - p.price), 6) for p in (turn.extreme, turn.level, turn.hold)] == [3.9, 6.1, 4.9]
    assert find_turn(s.pivots, sign, ist(9, 15), worst - sign) is None, "price went further: that low was not the end"
    assert find_turn(s.pivots, sign, ist(9, 40), worst) is None, "it belongs to an earlier pullback"
    assert find_turn(swings(flip(down_up[:-1])).pivots, sign, ist(9, 15), worst) is None, "higher low not confirmed"
    lower = swings(flip([7, 6, 5, 4, 5, 6, 5, 3, 4, 5]))
    assert find_turn(lower.pivots, sign, ist(9, 15), worst) is None


# ------------------------------------------------------------------ from trend to trade
@both_ways
def test_breakout_entry(mirror):
    res = run(RUNS_AWAY, mirror=mirror)
    (t,), (s,) = res.trades, res.setups
    assert t["direction"] == ("SELL" if mirror else "BUY") and t["entry_ts"] == at("11:40").isoformat()
    d = s["details"]
    assert s["outcome"] == "TRADED" and d["pullback_depth"] == 0.3 and d["intended_entry"] == price(1213.6, mirror)
    assert d["impulse"]["end"]["price"] == price(1216, mirror) and d["turn"]["stop_level"]["price"] == price(1211, mirror)
    assert [e["to"] for e in d["events"]] == [
        "WAITING_FOR_PULLBACK", "WAITING_FOR_CONFIRMATION", "WAITING_FOR_ENTRY", "POSITION_OPEN", "POSITION_CLOSED"]
    assert d["confirmation_candle"] == at("11:35").isoformat() and d["confirmation_session"] == "mid"
    assert d["turn"]["stop_level"]["confirmed"] == at("11:35").isoformat()
    risk = abs(t["entry_price"] - t["initial_stop"])
    assert abs(t["exit_price"] - t["entry_price"]) == pytest.approx(3 * risk, abs=0.06) and t["exit_reason"] == "TARGET"


@both_ways
def test_retest_entry_buys_the_broken_level(mirror):
    res = run(RETESTED, RETEST, mirror)
    (t,), (s,) = res.trades, res.setups
    atr = s["details"]["features"]["EXECUTION"]["atr"]
    stop = 1211 - 0.1 * atr
    assert t["entry_price"] == price(1213, mirror) and at("11:50") < datetime.fromisoformat(t["entry_ts"]) < at("11:55")
    assert abs(t["initial_stop"] - (2 * MIRROR - stop if mirror else stop)) <= 0.05
    risk = abs(t["entry_price"] - t["initial_stop"])
    assert t["initial_risk"] == pytest.approx(risk, abs=1e-4) and t["exit_reason"] == "TARGET"
    assert abs(t["exit_price"] - t["entry_price"]) == pytest.approx(3 * risk, abs=0.06)
    assert t["entry_mode"] == "LIMIT" and t["signal_ts"] == at("11:40").isoformat()


@both_ways
def test_a_retest_that_never_comes_is_not_chased(mirror):
    res = run(RUNS_AWAY, RETEST, mirror)
    (s,) = res.setups
    assert not res.trades and (s["outcome"], s["reasons"]) == ("MISSED", ["ENTRY_EXPIRED"])
    assert s["details"]["events"][-1]["at"] == at("12:05").isoformat(), "five 5m candles after 11:40"
    m = s["details"]["missed"]
    assert m["target_without_entry"] and not (m["touched_in_time"] or m["touched_later"] or m["stop_breached"])


def test_touching_the_limit_is_not_a_fill():
    touch = [*SETUP, ("11:45", 1214.5), ("11:55", 1213), ("12:40", 1226), ("15:30", 1226)]
    res = run(touch, RETEST)
    assert not res.trades and res.setups[0]["details"]["missed"]["touched_in_time"]
    touched = merged(RETEST, {"entry": {"fill_through_ticks": 0}})
    assert len(run(touch, touched).trades) == 1, "only if the config says that touching is enough"


def test_the_confirmation_candle_itself_never_fills_the_order():
    """It opened at 1212.75 and passed 1213 on its way up, before the order existed."""
    (t,) = run(RETESTED, RETEST).trades
    assert datetime.fromisoformat(t["entry_ts"]) > at("11:40")


@both_ways
def test_entry_and_stop_in_one_candle_is_a_loss(mirror):
    data = rising_days(mirror=mirror) + path(RETESTED, mirror=mirror)
    i = next(i for i, b in enumerate(data) if b.start == at("11:52"))
    b = data[i]
    wide = (1209.0, 1225.0)  # one minute that reaches the limit, the stop and the target
    b.low, b.high = wide if not mirror else (2 * MIRROR - wide[1], 2 * MIRROR - wide[0])
    (t,) = run_data({"ABC": data}, RETEST).trades
    assert t["exit_reason"] == "STOP_LOSS" and t["entry_ts"][:16] == t["exit_ts"][:16] and t["gross_r"] == pytest.approx(-1)


def test_no_second_entry_on_the_same_setup_and_a_fresh_start_after_it():
    again = [*SETUP, ("11:45", 1214.5), ("11:55", 1212.5), ("12:10", 1205), ("12:30", 1214), ("15:30", 1214)]
    res = run(again, RETEST)
    assert len(res.trades) == 1 and res.trades[0]["exit_reason"] == "STOP_LOSS"
    ids = [s["details"]["id"] for s in res.setups]
    assert len(ids) == len(set(ids)) and sum(s["outcome"] == "TRADED" for s in res.setups) == 1


# ---------------------------------------------------------------------- pullback rules
@pytest.mark.parametrize("low, outcome", [
    (1212.0, "TRADED"),  # exactly 20%
    (1212.2, "INVALIDATED"),  # 19%: never a pullback, and then price goes on
    (1206.0, "TRADED"),  # exactly 50%
    (1205.8, "INVALIDATED")])  # 51%
def test_pullback_depth_limits(low, outcome):
    step = (1216 - low) / 6
    points = [("09:15", 1200), ("09:45", 1196), ("10:45", 1216), ("11:05", low), ("11:15", low + 3 * step),
              ("11:25", low + step), ("11:45", low + 4 * step), ("12:40", 1226), ("15:30", 1226)]
    (s,) = run(points).setups[:1]
    assert s["outcome"] == outcome, s["reasons"]
    if outcome == "INVALIDATED":
        assert s["reasons"] == (["IMPULSE_EXTENDED"] if low > 1212 else ["PULLBACK_TOO_DEEP"])


def test_a_lower_low_ends_the_setup_or_starts_the_turn_again():
    lower = [*SETUP[:-1], ("11:25", 1209), ("11:35", 1212.5), ("11:45", 1210), ("12:05", 1215), ("12:40", 1226), ("15:30", 1226)]
    (s,) = run(lower).setups[:1]
    assert s["details"]["turn"]["pullback_extreme"]["price"] == 1209 and s["outcome"] == "TRADED"
    assert s["details"]["turn"]["broken_level"]["price"] == 1212.5


def test_a_trend_that_goes_on_without_a_turn_is_let_go():
    straight = [*SETUP[:4], ("12:00", 1226), ("15:30", 1226)]
    s = run(straight).setups[0]
    assert s["reasons"] == ["TREND_RESUMED_WITHOUT_CONFIRMATION"] and s["details"]["stage"] == "PULLBACK"


def test_a_setup_does_not_survive_the_day():
    late = [("09:15", 1200), ("13:30", 1196), ("14:30", 1216), ("15:00", 1210), ("15:30", 1210.5)]
    next_day = date(2026, 12, 17)
    data = {"ABC": rising_days() + path(late) + path([("09:15", 1210), ("10:00", 1214), ("15:30", 1214)], next_day)}
    res = run_data(data)
    assert not res.trades
    (s,) = [s for s in res.setups if s["trading_date"] == DAY.isoformat()]
    assert (s["outcome"], s["reasons"]) == ("INVALIDATED", ["SESSION_END"])


# ------------------------------------------------------------- filters, one at a time
def only(**over):
    return merged(V1, over)


def test_every_filter_rejects_on_its_own_and_says_so(monkeypatch):
    base = run(RUNS_AWAY).setups[0]["details"]["checks"]
    real = rules.features
    weak = {"adx_slope": -1.0, "rsi_slope": -1.0}
    monkeypatch.setattr(rules, "features", lambda f, p: {**real(f, p), **weak} if f.bars else {})
    for params, reason in ((only(market_regime={"enabled": True}), "REGIME:TRANSITIONING"),
                           (only(momentum={"enabled": True}), "MOMENTUM"),
                           *((only(confirmation={"adx_mode": m}), "ADX_CONFIRMATION") for m in ADX_MODES[1:])):
        (s,) = run(RUNS_AWAY, params).setups[:1]
        assert (s["outcome"], s["reasons"]) == ("REJECTED", [reason])
        assert s["details"]["confirmed"] and s["details"]["features"]["TREND"]["adx_slope"] == -1
    assert run(RUNS_AWAY).trades, "without filters the same setup trades"
    assert set(base["adx"]) == set(ADX_MODES), "what each filter would have said is recorded anyway"


def test_the_stop_distance_filter():
    tight = only(risk={"stop_distance_filter": True, "max_stop_atr": 0.5})
    (s,) = run(RUNS_AWAY, tight).setups[:1]
    assert s["reasons"] == ["STOP_TOO_FAR"] and s["details"]["checks"]["risk_atr"] > 0.5
    assert run(RUNS_AWAY, only(risk={"stop_distance_filter": False, "max_stop_atr": 0.5})).trades


def test_the_order_is_cancelled_when_the_trend_ends(monkeypatch):
    real = TrendPullbackStrategy._no_longer_valid
    monkeypatch.setattr(TrendPullbackStrategy, "_no_longer_valid",
                        lambda self, s: "TREND:SMA_FLAT" if s.setup.waited == 2 else real(self, s))
    (s,) = run(RETESTED, RETEST).setups[:1]
    assert (s["outcome"], s["reasons"]) == ("MISSED", ["TREND:SMA_FLAT"])
    assert s["details"]["missed"]["touched_later"], "the retest at 11:52 came after the cancellation"


def test_the_regime_is_asked_again_while_the_order_waits():
    strat = TrendPullbackStrategy("tp", [7], {"profile": "intraday"})

    class S:
        frames = {"TREND": None}
        setup = type("X", (), {"sign": 1})

    for f, why in ((feats(), ""), (feats(adx_slope=-1), "REGIME:TRANSITIONING"), (feats(close=90), "TREND:PRICE_AND_SMA_DISAGREE"),
                   (feats(close=90, sma_slope=-1), "TREND:REVERSED")):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(rules, "features", lambda frame, p, f=f: f)
            assert strat._no_longer_valid(S) == why


# ------------------------------------------------------------------ sessions and hours
def test_sessions_limit_entries_at_the_moment_of_the_order():
    sessions = MarketSessions()
    blocked = run(RETESTED, RETEST, gate=sessions.gate(frozenset(["opening", "closing"])))
    (s,) = blocked.setups[:1]
    assert not blocked.trades and s["reasons"] == ["ORDER_REFUSED:session not allowed: mid"]
    assert len(run(RETESTED, RETEST, gate=sessions.gate(frozenset(["mid"]))).trades) == 1


def shifted(points, minutes):
    f = lambda t: (datetime.strptime(t, "%H:%M") + timedelta(minutes=minutes)).strftime("%H:%M")
    return [points[0], *((f(t), p) for t, p in points[1:-1]), points[-1]]


def test_a_waiting_order_ends_with_its_session_but_a_position_does_not():
    sessions = MarketSessions()
    late = shifted(RETESTED, 45)  # confirmed 12:25 in mid, retest 12:37 in closing
    (s,) = run(late, RETEST, gate=sessions.gate(frozenset(["mid"]))).setups[:1]
    assert s["details"]["confirmed"] == at("12:25").isoformat() and s["reasons"] == ["MARKET_SESSION_ENDED"]
    (t,) = run(shifted(RETESTED, 15), RETEST, gate=sessions.gate(frozenset(["mid"]))).trades
    assert (t["entry_session"], t["exit_session"]) == ("mid", "closing"), "managed after its session"
    assert t["details"]["signal"]["order_session"] == "mid" and t["signal_session"] == "mid"


def test_no_entry_after_entry_hours():
    (s,) = run(shifted(RUNS_AWAY, 165)[:-2] + [("15:30", 1218)]).setups[:1]  # confirmed at 14:25
    assert s["outcome"] == "TRADED"
    (s,) = run(shifted(RUNS_AWAY, 195)[:-2] + [("15:30", 1218)]).setups[:1]
    assert s["reasons"] == ["OUTSIDE_ENTRY_WINDOW"]
    (s,) = run(shifted(RETESTED, 180)[:-2] + [("15:30", 1218)], RETEST).setups[:1]  # confirmed 14:40, retest 14:52
    assert s["outcome"] == "MISSED", "the order must not outlive entry hours"


# ------------------------------------------------------------------------- exits
def test_structural_trail_only_tightens_at_confirmed_swings():
    trail = merged(V1, {"exit": {"type": "STRUCTURAL_TRAIL"}})
    points = [*SETUP, ("12:00", 1218), ("12:15", 1215), ("12:45", 1230), ("13:00", 1226), ("13:30", 1240), ("14:30", 1215), ("15:30", 1215)]
    (t,) = run(points, trail).trades
    moves = t["details"]["stop_history"]
    assert t["exit_reason"] == "PROFIT_LOCK_STOP" and t["gross_r"] > 3, "no target holds it back"
    assert [m[2] for m in moves] == sorted(m[2] for m in moves) and len(moves) == 2
    assert moves[0][0] >= at("12:25").isoformat(), "two candles after the low at 12:15"
    assert moves[0][2] < 1215 < moves[1][2] < 1226


def test_exit_on_the_opposite_structure():
    opposite = merged(V1, {"exit": {"type": "OPPOSITE_STRUCTURE"}})
    points = [*SETUP, ("12:30", 1232), ("12:45", 1227), ("12:55", 1230), ("13:20", 1222), ("15:30", 1222)]
    (t,) = run(points, opposite).trades
    assert t["exit_reason"] == "OPPOSITE_STRUCTURE" and at("13:00") < datetime.fromisoformat(t["exit_ts"]) < at("13:15")


def test_square_off_still_applies():
    slow = [*SETUP, ("11:45", 1214.5), ("15:30", 1215)]
    (t,) = run(slow).trades
    assert t["exit_reason"] == "SQUARE_OFF" and t["exit_ts"] <= at("15:10").isoformat()


# ------------------------------------------------------------- no look-ahead, more stocks, other candles
def test_no_look_ahead():
    """What came before a moment is the same whatever comes after it."""
    days = trading_days(DAY, 40)
    data = minute_candles(7, days, vol=0.6, seed=3)
    cut = datetime.combine(days[-6], datetime.min.time(), IST)
    start = days[-20]
    whole = run_data({"ABC": [c.copy() for c in data]}, trade_from=start)
    part = run_data({"ABC": [c.copy() for c in data if c.start < cut]}, trade_from=start)
    before = lambda res: [(s["setup_start"], s["outcome"], s["reasons"]) for s in res.setups if s["trading_date"] < days[-7].isoformat()]
    assert before(whole) == before(part) and len(before(part)) > 10
    for s in whole.setups:
        d = s["details"]
        assert d["impulse"]["end"]["confirmed"] <= d["created"]
        for role in d["features"].values():
            assert role["at"] <= d["events"][-1]["at"]
        if d["turn"]:
            assert d["turn"]["stop_level"]["confirmed"] <= d["confirmed"]


def test_timeframes_are_synchronised_at_the_decision():
    """At 12:15 a 60m, a 15m and a 5m candle end together: all three are known."""
    (s,) = run(shifted(RUNS_AWAY, 35)).setups[:1]
    assert s["details"]["confirmed"] == at("12:15").isoformat()
    assert {r: f["at"] for r, f in s["details"]["features"].items()} == dict.fromkeys(rules.ROLES, at("12:15").isoformat())
    (s,) = run(RUNS_AWAY).setups[:1]
    ends = {r: f["at"][11:16] for r, f in s["details"]["features"].items()}
    assert ends == {"TREND": "11:15", "PULLBACK": "11:30", "EXECUTION": "11:40"}, "only completed candles"


def test_stocks_do_not_influence_each_other():
    long, short = rising_days() + path(RUNS_AWAY), rising_days(token=8, mirror=True) + path(RUNS_AWAY, token=8, mirror=True)
    together = run_data({"ABC": long, "XYZ": short}).trades
    assert {(t["symbol"], t["direction"]) for t in together} == {("ABC", "BUY"), ("XYZ", "SELL")}
    alone = run(RUNS_AWAY).trades
    assert [t["net_pnl"] for t in together if t["symbol"] == "ABC"] == [t["net_pnl"] for t in alone]


def test_the_same_rules_on_other_candles():
    """The setup at a fifth of its size, on 12m/3m/1m candles."""
    from algotrade.timeframes import parse_profile

    start = datetime.strptime("09:15", "%H:%M")
    quick = [((start + (datetime.strptime(t, "%H:%M") - start) / 5).strftime("%H:%M"), p) for t, p in RUNS_AWAY[:-1]]
    profiles = {"quick": parse_profile({"name": "quick", "trend": "12m", "pullback": "3m", "execution": "1m",
                                        "overnight": False, "mandatory_square_off": True, "product": "MIS"})}
    res = run([*quick, ("15:30", 1226)], profile="quick", profiles=profiles)
    (s,) = [s for s in res.setups if s["outcome"] == "TRADED"][:1]
    d = s["details"]
    assert (d["impulse"]["end"]["price"], d["turn"]["broken_level"]["price"], d["turn"]["stop_level"]["price"]) == (1216, 1213, 1211)
    assert d["pullback_depth"] == 0.3


def test_not_enough_history_means_no_trade():
    res = run(RUNS_AWAY, history=8)
    assert not res.trades and not res.setups


# -------------------------------------------------------------------------- settings
def test_settings():
    p = TrendPullbackParams.parse({"market_regime": {"min_adx": 25}, "quantity": 2})
    assert p.market_regime.min_adx == 25.0 and p.confirmation.adx_mode == "ALL_THREE_ALIGNED" and p.entry.type == "STRUCTURAL_RETEST"
    for bad, word in (({"speed": 1}, "unknown"), ({"entry": {"typ": "X"}}, "unknown"), ({"entry": {"type": "X"}}, "one of"),
                      ({"momentum": {"enabled": 1}}, "bool"), ({"pullback": {"min_retracement": 0.6}}, "min_retracement"),
                      ({"indicators": {"atr": 10}}, "equal"), ({"quantity": 0}, "quantity"), ({"trend": 3}, "table"),
                      ({"entry": {"expiry_candles": 0}}, "at least"), ({"risk": {"max_stop_atr": -1}}, "negative")):
        with pytest.raises(ValueError, match=word):
            TrendPullbackParams.parse(bad)


def test_variants_add_one_component_at_a_time():
    v = {k: TrendPullbackParams.parse(x["params"]) for k, x in variants(["opening", "mid", "closing"]).items()}
    on = lambda p: (p.market_regime.enabled, p.momentum.enabled, p.confirmation.adx_mode, p.entry.type, p.risk.stop_distance_filter)
    chain = [on(v[f"V{i}"]) for i in range(1, 7)]
    assert all(sum(a != b for a, b in zip(x, y)) == 1 for x, y in zip(chain, chain[1:]))
    assert on(v["V6"]) == on(TrendPullbackParams()), "the defaults are the complete strategy"
    assert v["V7-mid"] == v["V6"] and variants(["mid"])["V7-mid"]["allowed_sessions"] == ["mid"]
    assert {v[k].confirmation.adx_mode for k in ("A-higher", "A-two", "A-all", "A-aligned")} == set(ADX_MODES[1:])


def test_it_refuses_real_money():
    s = TrendPullbackStrategy("tp", [7], {"profile": "intraday"})
    with pytest.raises(ValueError, match="paper trading only"):
        s.configure_runtime({"run_mode": "live"})


# ------------------------------------------------------------------------ paper trading
class Paper(Harness):
    """The real app, paper broker and event loop. History up to ``until``, then ticks."""

    def __init__(self, tmp_path, points, params, until="11:35", mirror=False):
        super().__init__(tmp_path, make_cfg(session={"first_entry": "09:30"}), start=at(until))
        from algotrade.marketdata.candles import resample

        self.app.journal = self.db = StrategyDB(tmp_path / "strategy.sqlite", "paper")
        bars = rising_days(RELIANCE.token, mirror) + path(points, token=RELIANCE.token, mirror=mirror)
        self.store.add_instrument(RELIANCE, (5, 15, 60))
        past = [b for b in bars if b.start < at(until)]
        for tf in (5, 15, 60):
            self.store.preload(RELIANCE.token, tf, [c for c in resample(past, tf) if c.complete][-400:], at(until))
        self.tp = TrendPullbackStrategy("tp", [RELIANCE.token], {"profile": "intraday", "quantity": 1, **params})
        self.app.add_strategy(self.tp, self.tp.journal_id)
        self.tp.on_start(self.app.strategies.context("tp"))
        self.todo = [b for b in bars if b.start >= at(until)]

    def play(self, until):
        while self.todo and self.todo[0].start < at(until):
            b = self.todo.pop(0)
            for second, px in ((1, b.open), (30, (b.open + b.close) / 2), (58, b.close)):
                t = b.start + timedelta(seconds=second)
                self.tick(RELIANCE, round(round(px / 0.05) * 0.05, 2), advance=(t - self.clock.now()).total_seconds())

    @property
    def stock(self):
        return self.tp.stocks[RELIANCE.token]


def test_paper_trading_takes_the_same_trade_as_the_replay(tmp_path):
    h = Paper(tmp_path, RETESTED, RETEST)
    h.play("11:41")
    (pos,) = h.engine.active()
    assert h.stock.state == "WAITING_FOR_ENTRY" and pos.open_qty == 0 and pos.entry.price == 1213
    h.play("11:57")
    (pos,) = h.engine.active()
    assert pos.live_exit.protective and pos.entry_avg <= 1213 and h.stock.state == "POSITION_OPEN"
    h.play("12:30")
    h.db.flush()
    (live,) = h.db.query("SELECT * FROM trades")
    (t,) = run(RETESTED, RETEST).trades
    assert live["exit_reason"] == t["exit_reason"] == "TARGET" and live["strategy_id"] == "trend-pullback-v1"
    assert live["initial_stop"] == pytest.approx(t["initial_stop"], abs=0.051)
    assert h.stock.state in ("POSITION_CLOSED", "WAITING_FOR_TREND", "WAITING_FOR_IMPULSE")


def test_paper_order_is_cancelled_when_it_expires_and_never_sent_again(tmp_path):
    h = Paper(tmp_path, RUNS_AWAY, RETEST)
    h.play("12:07")
    assert not h.engine.active() and not h.broker.open_orders()
    h.db.flush()
    (row,) = h.db.query("SELECT outcome, reasons FROM setups")
    assert row["outcome"] == "MISSED" and json.loads(row["reasons"]) == ["ENTRY_EXPIRED"]
    h.play("13:00")
    assert len(h.broker.placed) == 1


def test_a_restart_neither_repeats_a_trade_nor_chases_an_old_breakout(tmp_path):
    h = Paper(tmp_path, RUNS_AWAY, V1)
    h.play("11:42")
    assert len(h.broker.placed) >= 1
    late = Paper(tmp_path / "b", RUNS_AWAY, V1, until="11:50")  # the app was off at 11:40
    late.play("12:20")
    assert not late.broker.placed


def test_missing_candles_stop_the_hunt_until_they_are_back(tmp_path):
    h = Paper(tmp_path, RUNS_AWAY, V1)
    ctx = h.app.strategies.context("tp")
    h.tp.on_data_gap(ctx, RELIANCE.token, 5, [at("11:30")])
    h.play("11:50")
    assert not h.broker.placed and h.stock.why == "INSUFFICIENT_DATA"
    h.tp.on_backfill(ctx, RELIANCE.token)
    assert all(f.ready for f in h.stock.frames.values())
    assert h.tp.snapshot(ctx)["watched"][0]["trend_pullback"]["state"] == "WAITING_FOR_TREND"


# ------------------------------------------------------------ overnight profiles
def test_an_overnight_order_waits_for_the_next_entry_window():
    """Swing rules on faster candles: confirmed after the last entry time, bought the next morning."""
    from dataclasses import replace

    from algotrade.timeframes import Timeframe

    fast = replace(DEFAULT_PROFILES["swing"], trend=Timeframe("60m"), pullback=Timeframe("15m"), execution=Timeframe("5m"))
    late = shifted(RETESTED, 205)[:-3]  # confirmed at 15:05
    late = [p for p in late if p[0] < "15:30"] + [("15:30", 1214)]
    nxt = date(2026, 12, 17)
    data = {"ABC": rising_days() + path(late) + path([("09:15", 1214), ("09:25", 1214), ("09:40", 1212.5), ("11:00", 1230), ("15:30", 1230)], nxt)}
    over = merged(RETEST, {"entry": {"expiry_candles": 12}})
    res = run_data(data, over, "swing", profiles={**DEFAULT_PROFILES, "swing": fast})
    (t,) = [t for t in res.trades]
    assert t["signal_ts"] >= at("09:30", nxt).isoformat() and t["entry_price"] == 1213
    s = next(s for s in res.setups if s["outcome"] == "TRADED")
    assert s["details"]["confirmed"] == at("15:05").isoformat(), "the setup lived through the night"


# --------------------------------------------------------------- command line and research
CONFIG = """
mode = "paper"
data_dir = "{data}"
[[strategies]]
name = "trend_pullback"
class = "algotrade.strategies.trend_pullback:TrendPullbackStrategy"
symbols = ["NSE:ABC"]
[strategies.params]
profiles = ["intraday"]
quantity = 1
"""


@pytest.fixture(scope="module")
def researched(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("research")
    (tmp / "csv").mkdir()
    days = trading_days(DAY, 45)
    for symbol, seed in (("ABC", 3), ("XYZ", 5)):
        with open(tmp / "csv" / f"{symbol}.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "open", "high", "low", "close", "volume"])
            for c in minute_candles(1, days, vol=0.6, seed=seed):
                w.writerow([c.start.isoformat(), c.open, c.high, c.low, c.close, c.volume])
    (tmp / "config.toml").write_text(CONFIG.format(data=(tmp / "data").as_posix()))
    __main__.main(["replay", "--config", str(tmp / "config.toml"), "--csv-dir", str(tmp / "csv"), "--synthetic",
                   "--variants", "V1,V4,V5,V7-mid,F-retest", "--out", str(tmp / "out")])
    return tmp


def test_variants_from_the_command_line(researched):
    out = researched / "out"
    d = json.loads((out / "research.json").read_text(encoding="utf-8"))
    assert list(d["variants"]) == ["V1", "V4", "V5", "V7-mid", "F-retest"] and d["label"] == "SYNTHETIC"
    text = (out / "research.md").read_text(encoding="utf-8")
    assert "synthetic data" in text and "not a recommendation" in text
    run_json = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert run_json["status"] == "completed" and run_json["research_variants"] == list(d["variants"])
    with open(out / "research_metrics.csv", encoding="utf-8") as fh:
        rows = {(r["variant"], r["sample"], r["symbol"], r["session"]): r for r in csv.DictReader(fh)}
    for v in d["variants"]:
        a = rows[v, "ALL", "all", "all"]
        assert int(a["candidates"]) == int(a["rejected"]) + int(a["missed"]) + int(a["trades"])
        for col in ("candidates", "trades"):
            assert int(a[col]) == sum(int(rows[v, "ALL", s, "all"][col]) for s in ("ABC", "XYZ"))
            assert int(a[col]) == sum(int(rows[v, s, "all", "all"][col]) for s in ("IN_SAMPLE", "OUT_OF_SAMPLE"))
        assert d["funnels"][v][0]["left"] == int(a["candidates"]) and d["funnels"][v][-1]["left"] == int(a["trades"])
        left = [s["left"] for s in d["funnels"][v]]
        assert left == sorted(left, reverse=True)
    assert int(rows["V1", "ALL", "all", "all"]["trades"]) > 0
    e = d["entries"]["V1 against F-retest"]
    assert e["orders"] == e["filled"] + e["missed"]
    assert sum(r["candles"] for r in d["regimes"][1:]) == d["regimes"][0]["candles"] > 500
    assert len(d["walk_forward"]["folds"]) == 4


def test_a_variant_limited_to_a_session_trades_only_there(researched):
    db = StrategyDB(researched / "out" / "variant-V7-mid" / "replay.sqlite", "replay")
    assert {r["entry_session"] for r in db.query("SELECT entry_session FROM trades")} <= {"mid"}
    db.close()


@pytest.mark.parametrize("args, message", [(["--variants", "V99"], "unknown variants"),
                                           (["--variants", "V1", "--compare-sessions"], "choose either")])
def test_wrong_variants_are_refused(researched, args, message):
    with pytest.raises(SystemExit, match=message):
        __main__.main(["replay", "--config", str(researched / "config.toml"), "--csv-dir", str(researched / "csv"),
                       "--out", str(researched / "bad"), *args])


def test_the_example_config_has_it(tmp_path):
    with open("config.example.toml", encoding="utf-8") as fh:
        text = fh.read()
    start = text.index('# name = "trend_pullback"') - len("# [[strategies]]\n")
    block = "\n".join(line.removeprefix("# ") for line in text[start:].split("\n\n")[0].splitlines())
    (tmp_path / "c.toml").write_text(f'mode = "paper"\ndata_dir = "{tmp_path.as_posix()}"\n{block}', encoding="utf-8")
    cfg = load_config(tmp_path / "c.toml")
    (entry,) = cfg.strategies
    assert entry["replay_only"] is True and not plan_strategies(cfg)
    params = {k: v for k, v in entry["params"].items() if k != "profiles"}
    assert TrendPullbackParams.parse(params) == TrendPullbackParams.parse({"quantity": 1}), "it shows the defaults"


def test_contrast_needs_enough_cases_on_both_sides():
    rows = [{"trading_date": f"d{i}", "net_r": 1.0 if i % 2 else -1.0, "x": i % 2 == 1} for i in range(80)]
    assert research.verdict(research.contrast(rows, lambda r: r["x"])).startswith("higher")
    assert "too few" in research.verdict(research.contrast(rows[:40], lambda r: r["x"]))


def test_walk_forward_only_looks_back():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(200)]
    early = [{"trading_date": d.isoformat(), "net_r": 1.0 if i < 100 else -1.0} for i, d in enumerate(days)]
    late = [{"trading_date": d.isoformat(), "net_r": -1.0 if i < 100 else 1.0} for i, d in enumerate(days)]
    w = research.walk_forward({"early": early, "late": late}, days)
    assert [f["chosen"] for f in w["folds"]][:2] == ["early", "early"]
    assert w["folds"][2]["after"] == -1.0, "chosen for its past, judged by what followed"
