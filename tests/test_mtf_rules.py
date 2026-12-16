"""MTF_ADX_PULLBACK_V1: mandatory conditions, setup, live-break entry,
invalidation, stops and exit policies (shadow runner + fake market view,
no broker of any kind)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from algotrade.strategies.mtf_adx.exits import ExitPolicy
from algotrade.strategies.mtf_adx.params import VariantConfig, parse_params
from algotrade.strategies.mtf_adx.conditions import BuyRules, sma_distance

from .conftest import ist
from .mtf_fixtures import (SETUP_START, TOK, TOK2, FakeView, evaluate, forming, make_setup, shadow_runner, tick,
                           trigger_entry)


# ---------------------------------------------------------------- conditions
def test_all_mandatory_conditions_pass_on_fixture():
    v, r = FakeView(), shadow_runner()
    ev = evaluate(r, v)
    assert ev.ok and ev.ready, ev.failed


@pytest.mark.parametrize("tf,field,value,cond", [
    (2, "sma200", 101.0, "2m_sma20_above_sma200"),
    (2, "sma20", 99.9, "2m_sma20_rising"),
    (2, "adx", 19.5, "2m_adx_above_min"),
    (2, "adx", 23.9, "2m_adx_rising"),
    (2, "plus_di", 24.9, "2m_plus_di_rising"),
    (2, "minus_di", 15.1, "2m_minus_di_falling"),
    (5, "adx", 21.9, "5m_adx_rising"),
    (15, "plus_di", 11.0, "15m_plus_di_above_minus_di"),
])
def test_each_mandatory_condition_rejects(tf, field, value, cond):
    v, r = FakeView(), shadow_runner()
    v.mutate_last(TOK, tf, **{field: value})
    ev = evaluate(r, v)
    assert not ev.ok
    assert cond in ev.failed and len(ev.failed) <= 2
    st = make_setup(r, v)
    assert st.phase == "IDLE"


def test_adx_equal_to_threshold_is_not_above():
    v, r = FakeView(), shadow_runner()
    v.mutate_last(TOK, 2, adx=20.0)
    v.series[TOK][2][-2] = v.series[TOK][2][-2].__class__(**{**v.series[TOK][2][-2].__dict__, "adx": 19.0})
    assert evaluate(r, v).failed == ["2m_adx_above_min"]


def test_indicators_not_ready_blocks():
    v, r = FakeView(), shadow_runner()
    v.mutate_last(TOK, 5, adx=None)
    ev = evaluate(r, v)
    assert not ev.ok and not ev.ready and ev.failed == ["indicators_ready"]


# -------------------------------------------------------------------- setup
def test_valid_setup_records_trigger_and_stop():
    v, r = FakeView(), shadow_runner()
    st = make_setup(r, v)
    assert st.phase == "SETUP"
    s = st.setup
    assert s.trigger == 101.0  # setup open
    assert s.stop == pytest.approx(100.05)  # setup low 100.1 - 1 tick (0.05)
    assert s.expires == SETUP_START + timedelta(minutes=4)
    assert s.proximity[3] == "baseline"


def test_bullish_candle_is_not_a_setup():
    v, r = FakeView(), shadow_runner()
    v.mutate_last(TOK, 2, open=100.3, close=101.0)
    assert make_setup(r, v).phase == "IDLE"


def test_no_setup_outside_entry_window():
    v, r = FakeView(), shadow_runner()
    ev = evaluate(r, v)
    v.set_now(ist(9, 28))
    r.on_2m_close(TOK, ev, v)
    assert r.st(TOK).phase == "IDLE"
    v.set_now(ist(14, 45))
    r.on_2m_close(TOK, ev, v)
    assert r.st(TOK).phase == "IDLE"


def test_proximity_rejects_far_candle_and_strong_trend_exception():
    v, r = FakeView(), shadow_runner()
    # SMA20 well below the candle: distance 100.1 - 99.0 = 1.1 > 0.5 * 0.8
    v.mutate_last(TOK, 2, sma20=99.0)
    v.series[TOK][2][-2] = v.series[TOK][2][-2].__class__(**{**v.series[TOK][2][-2].__dict__, "sma20": 98.9})
    assert make_setup(r, v).phase == "IDLE"
    # strong 15m trend waives proximity
    v2, r2 = FakeView(), shadow_runner()
    v2.mutate_last(TOK, 2, sma20=99.0)
    v2.series[TOK][2][-2] = v2.series[TOK][2][-2].__class__(**{**v2.series[TOK][2][-2].__dict__, "sma20": 98.9})
    v2.mutate_last(TOK, 15, adx=31.0)
    st = make_setup(r2, v2)
    assert st.phase == "SETUP" and st.setup.proximity[3] == "strong_trend_exception"


def test_sma_distance_inside_range_is_zero():
    v = FakeView()
    c = v.series[TOK][2][-1]
    assert sma_distance(c, 100.5) == 0.0
    assert sma_distance(c, 99.1) == pytest.approx(1.0)
    assert sma_distance(c, 101.7) == pytest.approx(0.5)


# -------------------------------------------------------------------- entry
def test_live_break_enters_once_with_fill_based_risk():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v)
    st = trigger_entry(r, v, price=101.05)
    assert st.phase == "IN_TRADE"
    tr = st.trade
    # shadow fill at ask (ltp + 0.05) with 0 virtual slippage -> 101.10
    assert tr.entry_price == pytest.approx(101.10)
    assert tr.policy.risk == pytest.approx(101.10 - 100.05)
    # another crossing does nothing (setup consumed, one position per stock)
    r.on_tick(TOK, tick(v, TOK, 100.95), v)
    r.on_tick(TOK, tick(v, TOK, 101.1), v)
    assert len(r.exec.pos) == 1


def test_no_entry_while_trigger_candle_is_red():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v)
    forming(v, TOK, 101.2)  # trigger candle opened above the trigger
    r.on_tick(TOK, tick(v, TOK, 100.9, SETUP_START + timedelta(minutes=2, seconds=10)), v)
    r.on_tick(TOK, tick(v, TOK, 101.05, SETUP_START + timedelta(minutes=2, seconds=20)), v)
    assert r.st(TOK).phase == "SETUP"  # price 101.05 < candle open 101.2: red, keep watching


def test_setup_low_breach_invalidates():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v)
    forming(v, TOK, 100.3)
    r.on_tick(TOK, tick(v, TOK, 100.1, SETUP_START + timedelta(minutes=2, seconds=5)), v)
    assert r.st(TOK).phase == "IDLE"
    r.on_tick(TOK, tick(v, TOK, 101.2), v)
    assert not r.exec.pos  # never reused


def test_setup_expires_when_next_candle_closes():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v)
    forming(v, TOK, 100.3)
    r.on_tick(TOK, tick(v, TOK, 100.6, SETUP_START + timedelta(minutes=3)), v)
    v.append_2m(TOK, 100.3, 100.9, 100.2, 100.8)  # trigger candle closes without a crossing
    r.on_2m_close(TOK, evaluate(r, v), v)
    assert r.st(TOK).phase == "IDLE"
    # a tick after expiry can't use the old setup
    r.on_tick(TOK, tick(v, TOK, 101.3, SETUP_START + timedelta(minutes=4, seconds=5)), v)
    assert not r.exec.pos


def test_stale_data_invalidates_and_blocks_entry():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v)
    forming(v, TOK, 100.3)
    v.is_fresh = False
    r.on_tick(TOK, tick(v, TOK, 101.05, SETUP_START + timedelta(minutes=2, seconds=30)), v)
    assert not r.exec.pos
    assert r.st(TOK).phase == "IDLE"


def test_trend_revalidation_at_trigger():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v)
    v.mutate_last(TOK, 15, plus_di=5.0)  # trend broke before the crossing
    trigger_entry(r, v)
    assert not r.exec.pos


def test_entry_too_extended_is_rejected():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v)
    # jump straight to 101.6: 0.6 above the trigger, max slippage = min(0.5, 0.3R)
    st = trigger_entry(r, v, price=101.6)
    assert st.phase == "IDLE" and not r.exec.pos


def test_one_position_per_stock_and_independent_stocks():
    v, r = FakeView(), shadow_runner()
    make_setup(r, v, TOK)
    make_setup(r, v, TOK2)
    trigger_entry(r, v, TOK)
    trigger_entry(r, v, TOK2)
    assert set(r.exec.pos) == {TOK, TOK2}


def test_stop_tick_rounding():
    rules = BuyRules(parse_params({"stop_buffer_ticks": 2}))
    v = FakeView()
    assert rules.stop_price(v.series[TOK][2][-1], 0.05) == pytest.approx(100.0)


# ------------------------------------------------------------ trade management
def _in_trade(exit_mode="EXTEND_3R_5R"):
    v = FakeView()
    r = shadow_runner(VariantConfig("T", exit_mode=exit_mode))
    make_setup(r, v)
    trigger_entry(r, v)
    closed = []
    orig = r._on_closed
    r.exec.on_closed = lambda t, i: (closed.append(i), orig(t, i))
    return v, r, r.st(TOK).trade.policy, closed


def _px(pol, n):
    return round(pol.level(n) + 0.06, 2)


def test_stop_loss_exit_and_reason():
    v, r, pol, closed = _in_trade()
    r.on_tick(TOK, tick(v, TOK, 100.0, bid=100.0), v)
    assert closed and closed[0].reason == "STOP_LOSS"
    assert r.closed[0]["exit_reason"] == "STOP_LOSS"
    assert r.closed[0]["gross_r"] < -0.9


def test_fixed_3r_exits_at_target():
    v, r, pol, closed = _in_trade("FIXED_3R")
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    assert r.closed[0]["exit_reason"] == "TARGET_3R"
    assert r.closed[0]["reached_3r"] == 1


def test_extension_books_3r_when_momentum_fails():
    v, r, pol, closed = _in_trade()
    v.mutate_last(TOK, 2, adx=20.5)  # ADX no longer rising -> extension check fails
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    assert r.closed[0]["exit_reason"] == "TARGET_3R"
    assert r.closed[0]["details"]["extension_at_3r"]["adx_rising"] is False


def test_extension_4r_lock_then_5r_exit():
    v, r, pol, closed = _in_trade()
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    assert pol.extending and not closed
    assert pol.stop == pytest.approx(pol.initial_stop)  # original stop kept before 4R
    r.on_tick(TOK, tick(v, TOK, _px(pol, 4), bid=_px(pol, 4)), v)
    assert pol.stop == pytest.approx(pol.level(2))
    r.on_tick(TOK, tick(v, TOK, _px(pol, 5), bid=_px(pol, 5)), v)
    assert r.closed[0]["exit_reason"] == "TARGET_5R"


def test_extension_profit_lock_stop_after_4r():
    v, r, pol, closed = _in_trade()
    for n in (3, 4):
        r.on_tick(TOK, tick(v, TOK, _px(pol, n), bid=_px(pol, n)), v)
    back = round(pol.level(2) - 0.05, 2)
    r.on_tick(TOK, tick(v, TOK, back, bid=back), v)
    assert r.closed[0]["exit_reason"] == "PROFIT_LOCK_STOP"
    assert r.closed[0]["gross_r"] == pytest.approx(2.0, abs=0.1)


def test_extension_can_realise_less_than_3r():
    """Documented trade-off: after 3R the original stop stays until 4R."""
    v, r, pol, closed = _in_trade()
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    r.on_tick(TOK, tick(v, TOK, 99.9, bid=99.9), v)
    assert r.closed[0]["exit_reason"] == "STOP_LOSS"
    assert r.closed[0]["gross_r"] < 0
    assert r.closed[0]["reached_3r"] == 1


def test_momentum_lost_on_completed_candle_exits_extended_trade():
    v, r, pol, closed = _in_trade()
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    v.append_2m(TOK, 104, 105, 103.5, 104.5, minus_di=30.0)  # -DI rises -> momentum invalid
    r.on_2m_close(TOK, evaluate(r, v), v)
    assert r.closed[0]["exit_reason"] == "MOMENTUM_LOST"


def test_progressive_mode_moves_stops():
    v, r, pol, closed = _in_trade("PROGRESSIVE")
    r.on_tick(TOK, tick(v, TOK, _px(pol, 2), bid=_px(pol, 2)), v)
    assert pol.stop == pytest.approx(pol.entry)
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    assert pol.stop == pytest.approx(pol.level(1))
    r.on_tick(TOK, tick(v, TOK, pol.entry, bid=pol.entry), v)
    assert r.closed[0]["exit_reason"] == "PROFIT_LOCK_STOP"


def test_progressive_breakeven_reason():
    v, r, pol, closed = _in_trade("PROGRESSIVE")
    r.on_tick(TOK, tick(v, TOK, _px(pol, 2), bid=_px(pol, 2)), v)
    r.on_tick(TOK, tick(v, TOK, pol.entry - 0.1, bid=pol.entry - 0.1), v)
    assert r.closed[0]["exit_reason"] == "BREAKEVEN_STOP"


def test_extend_protect_1r_locks_at_3r():
    v, r, pol, closed = _in_trade("EXTEND_PROTECT_1R")
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    assert pol.stop == pytest.approx(pol.level(1))


@pytest.mark.parametrize("mode,n", [("FIXED_4R", 4), ("FIXED_5R", 5)])
def test_fixed_targets(mode, n):
    v, r, pol, closed = _in_trade(mode)
    for k in range(2, n + 1):
        r.on_tick(TOK, tick(v, TOK, _px(pol, k), bid=_px(pol, k)), v)
    assert r.closed[0]["exit_reason"] == f"TARGET_{n}R"


def test_exit_policy_never_widens_and_rejects_bad_risk():
    with pytest.raises(ValueError):
        ExitPolicy("FIXED_3R", 100.0, 100.0, 1, 0.05, ist(10, 0))
    pol = ExitPolicy("PROGRESSIVE", 100.0, 99.0, 1, 0.05, ist(10, 0))
    pol.on_price(103.0, 103.0, ist(10, 1), lambda: (True, {}))
    s = pol.stop
    assert pol._move(0, ist(10, 2), "x") is None and pol.stop == s


def test_shadow_square_off_flattens():
    v, r, pol, closed = _in_trade()
    tick(v, TOK, 101.3)
    r.flatten(ist(15, 10))
    assert r.closed[0]["exit_reason"] == "SQUARE_OFF"


def test_charges_and_net_r():
    v, r, pol, closed = _in_trade("FIXED_3R")
    r.on_tick(TOK, tick(v, TOK, _px(pol, 3), bid=_px(pol, 3)), v)
    row = r.closed[0]
    assert row["charges"] > 0
    assert row["net_pnl"] == pytest.approx(row["gross_pnl"] - row["charges"], abs=1e-3)
    assert row["net_r"] == pytest.approx(row["net_pnl"] / row["initial_risk"], abs=1e-3)
