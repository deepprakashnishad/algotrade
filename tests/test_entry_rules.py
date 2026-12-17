"""Entry rules chosen in the config: how long a setup lasts, what its low does,
and parameters that differ per profile. The defaults are covered elsewhere."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from algotrade.app import plan_strategies
from algotrade.clock import IST
from algotrade.config import ChargesConfig, ConfigError, config_from_dict
from algotrade.models import Candle
from algotrade.strategies.mtf_adx.core import VariantRunner
from algotrade.strategies.mtf_adx.executors import VirtualBook
from algotrade.strategies.mtf_adx.params import VariantConfig, parse_params
from algotrade.journal import StrategyDB
from algotrade.timeframes import DAY_MIN

from .conftest import ist
from .mtf_fixtures import SETUP_START, TOK, FakeView, evaluate, forming, good_2m, make_setup, shadow_runner, tick

MTF = "algotrade.strategies.mtf_adx:MtfAdxPullbackStrategy"
THU, FRI, MON, TUE, WED = (date(2026, 12, d) for d in (17, 18, 21, 22, 23))


# ------------------------------------------------------------- intraday candles
def next_candle(r, v, low=100.2, close=100.6, high=100.9):
    """The next 2m candle completes without triggering."""
    v.append_2m(TOK, 100.3, high, low, close)
    r.on_2m_close(TOK, evaluate(r, v), v)
    return r.st(TOK)


def cross(r, v):
    start = v.now()
    forming(v, TOK, 100.3, start)
    r.on_tick(TOK, tick(v, TOK, 100.9, start + timedelta(seconds=10)), v)
    r.on_tick(TOK, tick(v, TOK, 101.05, start + timedelta(seconds=20)), v)
    return r.st(TOK)


def test_setup_can_stay_valid_for_several_candles():
    v, r = FakeView(), shadow_runner(setup_valid_candles=3)
    make_setup(r, v)
    assert next_candle(r, v).phase == "SETUP" and next_candle(r, v).phase == "SETUP"
    st = cross(r, v)  # third candle after the setup
    assert st.phase == "IN_TRADE" and st.trade.setup.candle.start == SETUP_START
    assert st.trade.policy.stop == 100.05  # still the setup candle's low


def test_setup_ends_after_its_last_valid_candle():
    v, r = FakeView(), shadow_runner(setup_valid_candles=2)
    setup = make_setup(r, v).setup
    next_candle(r, v)
    assert next_candle(r, v).phase == "IDLE" and setup.reason == "VALID_CANDLES_PASSED"


def test_default_is_one_candle():
    v, r = FakeView(), shadow_runner()
    setup = make_setup(r, v).setup
    assert next_candle(r, v).phase == "IDLE" and setup.reason == "NEXT_CANDLE_CLOSED_WITHOUT_ENTRY"


def test_intraday_setup_never_reaches_the_next_day():
    v, r = FakeView(), shadow_runner(setup_valid_candles=5000)
    setup = make_setup(r, v).setup
    forming(v, TOK, 100.3, ist(9, 31, day=THU))
    for px in (100.9, 101.05):
        r.on_tick(TOK, tick(v, TOK, px, ist(9, 31, 10, day=THU)), v)
    assert r.st(TOK).phase == "IDLE" and setup.reason == "VALID_CANDLES_PASSED"


def test_late_confirmation_counts_while_the_setup_is_valid():
    v, r = FakeView(), shadow_runner(VariantConfig("E1", entry_mode="CLOSE_CONFIRMATION"), setup_valid_candles=2)
    make_setup(r, v)
    assert next_candle(r, v).setup.state == "PENDING"
    assert next_candle(r, v, close=101.1, high=101.2).setup.state == "CONFIRMED"


@pytest.mark.parametrize("invalidates,phase", [(True, "IDLE"), (False, "IN_TRADE")])
def test_price_touching_the_setup_low(invalidates, phase):
    v, r = FakeView(), shadow_runner(setup_low_invalidates=invalidates)
    make_setup(r, v)
    r.on_tick(TOK, tick(v, TOK, 100.0, v.now() + timedelta(seconds=1)), v)
    assert cross_same(r, v).phase == phase


def cross_same(r, v):
    forming(v, TOK, 100.3)
    for s, px in ((30, 100.9), (40, 101.05)):
        r.on_tick(TOK, tick(v, TOK, px, SETUP_START + timedelta(minutes=2, seconds=s)), v)
    return r.st(TOK)


def test_replay_bar_with_low_and_trigger_assumes_the_stop():
    """With the low ignored, the order inside the bar is unknown: assume the loss."""
    v, r = FakeView(), shadow_runner(setup_low_invalidates=False)
    make_setup(r, v)
    forming(v, TOK, 100.3)
    r.on_bar(TOK, Candle(TOK, 1, v.now(), 100.3, 101.5, 100.0, 101.2, 100, True), 100.3, v)
    [row] = r.closed
    assert (row["exit_reason"], row["ambiguous"]) == ("STOP_LOSS", 1) and row["net_r"] < -1


# ---------------------------------------------------------------- daily candles
def day(d, i=1, **kw):
    return replace(good_2m()[i], start=datetime(d.year, d.month, d.day, tzinfo=IST), timeframe=DAY_MIN, **kw)


def better(d, n, **kw):
    """A quiet green day on which every mandatory condition still holds."""
    c = good_2m()[1]
    vals = dict(open=100.4, high=100.9, low=100.3, close=100.6, sma20=c.sma20 + n, adx=c.adx + n,
                plus_di=c.plus_di + n, minus_di=c.minus_di - n)
    return day(d, **{**vals, **kw})


def daily_runner(tmp_path, **params):
    db = StrategyDB(tmp_path / "r.sqlite", "paper")
    p = parse_params({"virtual_slippage_ticks": 0, **params})
    r = VariantRunner(VariantConfig("V0"), p, VirtualBook(ChargesConfig(), 0, lambda t, i: None), db, "paper",
                      real=False, profile="long-term", overnight=True,
                      timeframes={"TREND": "1M", "PULLBACK": "1w", "EXECUTION": "1d"})
    v = FakeView()
    v.series[TOK][2] = [day(THU, 0), day(FRI)]
    return r, v, db


def close_day(r, v, d):
    v.set_now(ist(15, 30, 1, day=d))
    r.on_2m_close(TOK, evaluate(r, v), v)
    return r.st(TOK)


def trade_day(r, v, d, *moves, low=100.3):
    v.forming[TOK] = Candle(TOK, DAY_MIN, datetime(d.year, d.month, d.day, tzinfo=IST), 100.3, 101.1, low, 100.9, 1)
    for (hh, mm), px in moves:
        r.on_tick(TOK, tick(v, TOK, px, ist(hh, mm, day=d), ask=px), v)
    return r.st(TOK)


def test_daily_setup_waits_several_trading_days_and_survives_a_restart(tmp_path):
    r, v, db = daily_runner(tmp_path, setup_valid_candles=3)
    assert close_day(r, v, FRI).phase == "SETUP"
    # a crossing after the entry window doesn't use up a setup that is valid tomorrow
    assert trade_day(r, v, MON, ((11, 0), 100.9), ((15, 0), 101.05)).phase == "SETUP"
    v.series[TOK][2].append(better(MON, 1))
    assert close_day(r, v, MON).phase == "SETUP"
    db.flush()
    [text] = db.load_open("long-term").values()
    db.close()

    r2, v2, db2 = daily_runner(tmp_path, setup_valid_candles=3)
    v2.series[TOK][2] += [better(MON, 1)]
    assert r2.restore(TOK, text, v2) and r2.st(TOK).setup.candles == 1
    v2.series[TOK][2] += [better(TUE, 2)]  # Tuesday's candle closed while the app was off
    v2.set_now(ist(9, 0, day=WED))
    r2.catch_up(TOK, evaluate(r2, v2), v2)
    st = trade_day(r2, v2, WED, ((9, 20), 101.05), ((10, 0), 100.9), ((10, 1), 101.05))
    assert st.phase == "IN_TRADE" and st.trade.entry_time == ist(10, 1, day=WED)
    db2.close()


def test_daily_setup_ends_after_its_days(tmp_path):
    r, v, db = daily_runner(tmp_path, setup_valid_candles=2)
    setup = close_day(r, v, FRI).setup
    for n, d in enumerate((MON, TUE), 1):
        v.series[TOK][2].append(better(d, n))
        close_day(r, v, d)
    assert r.st(TOK).phase == "IDLE" and setup.reason == "VALID_CANDLES_PASSED"
    db.close()


def test_daily_low_reached_while_the_app_was_off(tmp_path):
    for invalidates, phase in ((True, "IDLE"), (False, "SETUP")):
        (tmp_path / str(invalidates)).mkdir()
        r, v, db = daily_runner(tmp_path / str(invalidates), setup_valid_candles=3, setup_low_invalidates=invalidates)
        close_day(r, v, FRI)
        v.series[TOK][2].append(better(MON, 1, low=99.0))
        v.set_now(ist(9, 0, day=TUE))
        r.catch_up(TOK, evaluate(r, v), v)
        assert r.st(TOK).phase == phase
        db.close()


# -------------------------------------------------------------------- settings
def plan(params):
    return plan_strategies(config_from_dict({"strategies": [{"name": "m", "class": MTF, "params": params}]}))


def test_parameters_can_differ_per_profile():
    [p] = plan({"profiles": ["scalping", "long-term"], "adx_min_2m": 22, "indicators": {"dmi_period": 10},
                "per_profile": {"long-term": {"setup_valid_candles": 5, "setup_low_invalidates": False,
                                              "first_entry": "10:00", "indicators": {"min_candles_15m": 36}}}})
    scalp, long = (p.klass(i.name, [], i.params).p for i in p.instances)
    assert (scalp.setup_valid_candles, scalp.setup_low_invalidates, f"{scalp.first_entry:%H:%M}") == (1, True, "09:30")
    assert (long.setup_valid_candles, long.setup_low_invalidates, f"{long.first_entry:%H:%M}") == (5, False, "10:00")
    assert scalp.adx_min_2m == long.adx_min_2m == 22
    assert (long.indicators.dmi_period, long.indicators.min_candles_15m, scalp.indicators.min_candles_15m) == (10, 36, 60)
    assert p.history()[43200] == 36 and p.history()[15] == 60  # each profile loads what it needs


@pytest.mark.parametrize("table,message", [
    ({"weekly": {"adx_min_2m": 1}}, "unknown trading profiles"),
    ({"swing": {"max_test_quantity": 50}}, "can't differ per profile"),
    ({"swing": {"timeframe": "5m"}}, "can't differ per profile"),
    ({"swing": 5}, "must be a table"),
])
def test_bad_per_profile_tables_are_refused(table, message):
    with pytest.raises(ConfigError, match=message):
        plan({"profile": "swing", "per_profile": table})


@pytest.mark.parametrize("raw", [{"setup_valid_candles": 0}, {"setup_valid_candles": 1.5},
                                 {"setup_valid_candles": True}, {"setup_low_invalidates": "false"}])
def test_bad_entry_rules_are_refused(raw):
    with pytest.raises(ValueError, match=next(iter(raw))):
        parse_params(raw)
