import os

import pytest

from algotrade.config import LIVE_CONSENT_ENV, ConfigError
from algotrade.execution.charges import order_charges, round_trip_charges
from algotrade.execution.validation import (OrderRateLimiter, OrderValidationError, marketable_limit, round_to_tick,
                                            validate_order)
from algotrade.models import Direction, Instrument, InstrumentType, OrderRequest, OrderType, Side
from algotrade.strategy.options import NoContract, OptionChain, OptionExecution
from algotrade.strategy.stops import FixedStop, InvalidStop, StopTracker, StructureStop, Target, TrailingStop

from .conftest import DAY, EXPIRY, RELIANCE, Harness, make_cfg, nifty_options

# ---------------------------------------------------------------- stops


def test_fixed_stop_variants():
    assert StopTracker(FixedStop(points=10), 100, 1).stop == 90
    assert StopTracker(FixedStop(percent=1), 200, -1).stop == 202
    assert StopTracker(FixedStop(price=95), 100, 1).stop == 95
    with pytest.raises(ValueError):
        FixedStop(points=1, percent=1)
    with pytest.raises(InvalidStop):
        StopTracker(FixedStop(price=101), 100, 1)


def test_structure_stop_with_buffer_and_rr_target():
    t = StopTracker(StructureStop(level=95, buffer=0.5), 100, 1, Target(rr=2))
    assert t.stop == 94.5 and t.initial_risk == 5.5 and t.target == 111
    t = StopTracker(StructureStop(level=105, buffer=1), 100, -1, Target(rr=1.5))
    assert t.stop == 106 and t.target == 91
    assert t.check(106) == "STOP" and t.check(91) == "TARGET" and t.check(100) is None


def test_trailing_stop_never_loosens():
    t = StopTracker(TrailingStop(initial_points=10, trail_points=4, activate_after_points=5), 100, 1)
    t.update(103)
    assert t.stop == 90  # not activated yet
    t.update(110)
    assert t.stop == 106
    t.update(107)
    assert t.stop == 106
    assert not t.tighten(100) and t.stop == 106
    assert t.check(106) == "STOP"
    s = StopTracker(TrailingStop(initial_percent=1, trail_percent=0.5), 1000, -1)
    s.update(980)
    assert s.stop == pytest.approx(984.9)


def test_target_on_wrong_side_rejected():
    with pytest.raises(InvalidStop):
        StopTracker(FixedStop(points=5), 100, 1, Target(price=99))


# ---------------------------------------------------------------- options


def test_option_selection_atm_itm_otm():
    ch = OptionChain(nifty_options())
    B, S = Direction.BULLISH, Direction.BEARISH
    atm_ce = ch.select("NIFTY", 24260, B, OptionExecution(), DAY, 50)
    assert (atm_ce.strike, atm_ce.instrument_type) == (24250, InstrumentType.CE)
    assert ch.select("NIFTY", 24260, B, OptionExecution(moneyness=1), DAY, 50).strike == 24200  # ITM call lower
    assert ch.select("NIFTY", 24260, B, OptionExecution(moneyness=-2), DAY, 50).strike == 24350
    assert ch.select("NIFTY", 24260, S, OptionExecution(moneyness=1), DAY, 50).strike == 24300  # ITM put higher
    assert ch.select("NIFTY", 24260, S, OptionExecution(), DAY).instrument_type is InstrumentType.PE
    with pytest.raises(NoContract):
        ch.select("NIFTY", 24260, B, OptionExecution(skip_expiry_day=True), EXPIRY, 50)
    with pytest.raises(NoContract):
        ch.select("NIFTY", 30000, B, OptionExecution(), DAY, 50)


# ---------------------------------------------------------------- charges


def test_equity_intraday_charges():
    cfg = make_cfg().charges
    c = round_trip_charges(RELIANCE, Side.BUY, 100, 2500, 2510, cfg)
    buy_t, sell_t = 250000, 251000
    assert c.brokerage == pytest.approx(40)  # 0.03% > 20 cap on both legs
    assert c.stt == pytest.approx(sell_t * 0.00025)
    assert c.txn == pytest.approx((buy_t + sell_t) * 0.0000307)
    assert c.stamp == pytest.approx(buy_t * 0.00003)
    assert c.gst == pytest.approx(0.18 * (c.brokerage + c.txn + c.sebi))
    small = order_charges(RELIANCE, Side.BUY, 1, 2500, cfg)
    assert small.brokerage == pytest.approx(0.75)  # 0.03% of 2500


def test_option_charges():
    cfg = make_cfg().charges
    opt = nifty_options()[0]
    c = round_trip_charges(opt, Side.BUY, 75, 100, 120, cfg)
    assert c.brokerage == 40
    assert c.stt == pytest.approx(75 * 120 * 0.0015)
    assert c.txn == pytest.approx(75 * 220 * 0.0003553)


# ---------------------------------------------------------------- validation


def _req(inst, qty=1, ot=OrderType.LIMIT, price=100.0, mp=None, side=Side.BUY):
    return OrderRequest(inst, side, qty, ot, price, "MIS", "ATtest", mp)


def test_order_validation_rules():
    opt = nifty_options()[0]
    validate_order(_req(opt, 75), 1e9)
    for req, msg in [
        (_req(opt, 70), "lot size"),
        (_req(opt, 1875), "freeze"),
        (_req(opt, 75, price=100.03), "tick"),
        (_req(opt, 75, OrderType.MARKET, None), "market protection"),
        (_req(RELIANCE, 1000, price=2500), "max_order_value"),
    ]:
        with pytest.raises(OrderValidationError, match=msg):
            validate_order(req, 1_000_000)
    stock_opt = Instrument(5, "RELIANCE26DEC2500CE", "NFO", InstrumentType.CE, 500, 0.05, "RELIANCE", 2500)
    with pytest.raises(OrderValidationError, match="stock options"):
        validate_order(_req(stock_opt, 500, OrderType.MARKET, None, mp=2), 1e9)
    index = Instrument(1, "NIFTY 50", "NSE", InstrumentType.INDEX)
    with pytest.raises(OrderValidationError, match="index"):
        validate_order(_req(index), 1e9)


def test_tick_rounding_keeps_limits_marketable():
    assert round_to_tick(100.01, 0.05, Side.BUY) == 100.05
    assert round_to_tick(100.04, 0.05, Side.SELL) == 100.0
    assert marketable_limit(100, Side.BUY, 0.05, 2) == 100.1
    assert marketable_limit(100, Side.SELL, 0.05, 2) == 99.9
    assert marketable_limit(0.05, Side.SELL, 0.05, 5) == 0.05  # never <= 0


def test_rate_limiter():
    r = OrderRateLimiter(per_second=2, per_minute=3, per_day=4)
    s = 1_000_000_000
    assert r.try_acquire(0) and r.try_acquire(1)
    assert not r.try_acquire(2)  # 2/s
    assert r.try_acquire(s + 1)
    assert not r.try_acquire(2 * s)  # 3/min
    assert r.try_acquire(61 * s)
    assert not r.try_acquire(200 * s)  # 4/day


# ---------------------------------------------------------------- config


def test_config_validation(monkeypatch):
    with pytest.raises(ConfigError, match="Live mode"):
        make_cfg(mode="live")
    monkeypatch.setenv(LIVE_CONSENT_ENV, "I_ACCEPT_REAL_MONEY_RISK")
    assert make_cfg(mode="live").is_live
    with pytest.raises(ConfigError, match="Unknown"):
        make_cfg(risk={"max_trade": 1})
    with pytest.raises(ConfigError, match="timeframes"):
        make_cfg(instruments=[{"symbol": "NSE:X", "timeframes": [4]}])
    with pytest.raises(ConfigError, match="max_daily_loss"):
        make_cfg(risk={"max_daily_loss": 0})
    with pytest.raises(ConfigError, match="Session times"):
        make_cfg(session={"last_entry": "15:15"})


def test_example_config_loads():
    from algotrade.config import load_config

    here = os.path.dirname(os.path.dirname(__file__))
    cfg = load_config(os.path.join(here, "config.example.toml"))
    assert cfg.mode == "paper"


# ---------------------------------------------------------------- strategy engine


def test_strategy_errors_are_contained_and_disable_strategy(tmp_path):
    from algotrade.strategy.base import Strategy

    class Boom(Strategy):
        timeframes = (1,)
        tick_based = True

        def on_tick(self, ctx, tick):
            raise RuntimeError("bug")

    h = Harness(tmp_path)
    h.app.strategies.add(Boom("boom", [RELIANCE.token]))
    for _ in range(4):
        h.tick(RELIANCE, 2500)
    assert "boom" in h.app.strategies.disabled
    assert "Strategy boom disabled" in h.alerts.titles()


def test_strategy_window_and_candle_delivery(tmp_path):
    from datetime import time

    from .conftest import ist

    h = Harness(tmp_path, start=ist(9, 29, 50))
    h.strat.windows = [(time(10, 0), time(11, 0))]
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, Direction.BULLISH, FixedStop(points=10))
    h.tick(RELIANCE, 2500, advance=15)  # 9:30:06, crosses a minute -> one completed candle
    assert not h.engine.positions  # outside the strategy's window
    assert [c.start.minute for c in h.strat.candles if c.token == RELIANCE.token] == [29]
    assert all(c.complete for c in h.strat.candles)


def test_subscribing_unknown_timeframe_fails(tmp_path):
    from algotrade.strategy.base import Strategy

    class Needs15(Strategy):
        timeframes = (15,)

    h = Harness(tmp_path)
    with pytest.raises(ValueError, match="not subscribed"):
        h.app.strategies.add(Needs15("n15", [RELIANCE.token]))
