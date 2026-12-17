"""Swing and long-term positions are held overnight and survive restarts; scalping
and intraday are flat every day. Paper broker and virtual books only."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from algotrade import codec
from algotrade.alerts import Level
from algotrade.clock import FakeClock
from algotrade.config import ChargesConfig
from algotrade.execution.broker import BrokerError
from algotrade.execution.charges import round_trip_charges
from algotrade.execution.engine import PosState
from algotrade.execution.kite_broker import KiteBroker
from algotrade.models import CNC, MIS, BrokerPosition, Direction, OrderRequest, OrderStatus, OrderType, Side
from algotrade.replay import fetch_kite_history, run_replay
from algotrade.risk.squareoff import Phase
from algotrade.strategies.mtf_adx import MtfAdxPullbackStrategy
from algotrade.strategies.mtf_adx.core import VariantRunner
from algotrade.strategies.mtf_adx.executors import VirtualBook
from algotrade.strategies.mtf_adx.params import VariantConfig, parse_params
from algotrade.journal import StrategyDB
from algotrade.strategy.base import Strategy
from algotrade.strategy.stops import FixedStop, Target
from algotrade.timeframes import DAY_MIN

from .conftest import INFY, RELIANCE, Harness, ist, make_cfg
from .mtf_fixtures import TOK, FakeView, evaluate, good_2m, good_5m, good_15m, snap, tick
from .strategy_fixtures import minute_candles, trading_days
from .test_mtf_integration import FixedSeries
from .test_replay_history import LAST, NOW, FakeKite

B = Direction.BULLISH
WED, THU, FRI, MON = (date(2026, 12, d) for d in (16, 17, 18, 21))


class Holder(Strategy):
    roles = ("EXECUTION",)


def harness(tmp_path, start=ist(14, 0), **over):
    cfg = make_cfg(**{"risk": {"cooldown_seconds": 0, "max_open_positions": 3}, **over})
    h = Harness(tmp_path, cfg, start=start)
    for inst in (RELIANCE, INFY):
        h.store.add_instrument(inst, [2, 15])
    for profile in ("scalping", "swing"):
        h.app.add_strategy(Holder(profile, [RELIANCE.token, INFY.token], {"profile": profile}))
    return h


def buy(h, profile, inst=RELIANCE, price=2500.0, stop=50, **kw):
    h.tick(inst, price)
    ctx = h.app.strategies.context(profile)
    ok, why = ctx.submit(ctx.signal(inst.token, B, FixedStop(points=stop), **kw))
    assert ok, why
    h.tick(inst, price)
    return next(p for p in h.engine.active() if p.traded == inst)


def go(h, when, *prices):
    """Jump to ``when``, then tick and run the timers for a few seconds."""
    h.clock.set(when)
    h.app.step()
    for _ in range(5):
        for inst, px in prices:
            h.tick(inst, px, advance=0)
        h.advance(1)


def restart(h, tmp_path, when):
    h.risk_store.close()
    h2 = harness(tmp_path, start=when)
    h2.app.startup_checks()
    return h2


def resting_sl(h, inst=RELIANCE):
    return [o for o in h.broker.open_orders() if o.tradingsymbol == inst.tradingsymbol and o.order_type is OrderType.SL]


# ------------------------------------------------------------- square-off
def test_square_off_closes_intraday_and_keeps_swing(tmp_path):
    h = harness(tmp_path)
    day, held = buy(h, "scalping"), buy(h, "swing", INFY, 1500.0)
    assert (day.product, held.product) == (MIS, CNC)
    assert {o.req.product for o in h.broker.orders.values() if o.req.instrument == INFY} == {CNC}  # entry and stop
    go(h, ist(15, 10), (RELIANCE, 2501.0), (INFY, 1501.0))
    assert day.state is PosState.CLOSED and day.exit_reason.startswith("SQUAREOFF")
    assert held.state is PosState.OPEN and resting_sl(h, INFY)
    assert h.app.squareoff.phase is Phase.CONFIRMED  # the swing stop order doesn't keep it waiting
    assert {p.product: p.net_qty for p in h.broker.positions()} == {MIS: 0, CNC: 5}
    h.risk_store.close()


def test_kill_switch_closes_overnight_positions_too(tmp_path):
    h = harness(tmp_path, risk={"max_daily_loss": 300, "cooldown_seconds": 0})
    p = buy(h, "swing", stop=100)
    for _ in range(4):
        h.tick(RELIANCE, 2465.0)
    assert h.risk.state.kill and p.state is PosState.CLOSED and "daily loss" in p.exit_reason
    assert h.app.squareoff.phase is Phase.CONFIRMED
    h.risk_store.close()


def test_only_bought_shares_can_be_held_overnight(tmp_path):
    h = harness(tmp_path)
    h.tick(RELIANCE, 2500.0)
    ctx = h.app.strategies.context("swing")
    ok, why = ctx.submit(ctx.signal(RELIANCE.token, Direction.BEARISH, FixedStop(points=50)))
    assert not ok and "only bought shares" in why and not h.broker.orders
    h.risk_store.close()


def test_swing_position_blocks_other_profiles_on_the_same_stock(tmp_path):
    h = harness(tmp_path)
    buy(h, "swing")
    ctx = h.app.strategies.context("scalping")
    ok, why = ctx.submit(ctx.signal(RELIANCE.token, B, FixedStop(points=50)))
    assert not ok and "averaging disabled" in why
    h.risk_store.close()


# --------------------------------------------------------- across the night
def test_held_over_a_weekend_in_one_process(tmp_path):
    """Day orders expire at the close; the stop is placed again at the next open,
    and prices outside market hours are ignored."""
    h = harness(tmp_path, start=ist(14, 0, day=FRI))
    p = buy(h, "swing")
    first = resting_sl(h)[0].order_id
    go(h, ist(15, 30, day=FRI))
    assert h.broker.orders[first].status is OrderStatus.CANCELLED and not resting_sl(h)
    go(h, ist(11, 0, day=FRI + timedelta(days=1)))  # Saturday
    go(h, ist(9, 5, day=MON), (RELIANCE, 2300.0))  # pre-open auction, far below the stop
    assert p.state is PosState.OPEN and not resting_sl(h)
    assert h.risk.unrealized == pytest.approx(0.0, abs=0.01) and not h.risk.state.kill
    go(h, ist(9, 15, day=MON), (RELIANCE, 2498.0))
    [sl] = resting_sl(h)
    assert sl.trigger_price == 2450.0 and p.state is PosState.OPEN
    assert not [a for a in h.alerts.alerts if a.level is Level.CRITICAL or "cancelled outside" in a.title]
    assert h.app.squareoff.phase is Phase.IDLE and h.risk.block_reason is None  # Friday's square-off is over
    h.risk_store.close()


def test_gap_below_the_stop_exits_at_the_open(tmp_path):
    h = harness(tmp_path)
    p = buy(h, "swing")
    go(h, ist(15, 31))
    go(h, ist(9, 15, day=THU), *[(RELIANCE, 2400.0)] * 2)
    h.advance(5)
    assert p.state is PosState.CLOSED and p.exit_reason == "STOP" and p.exit_avg < 2450
    h.risk_store.close()


def test_exit_decided_after_the_close_goes_out_at_the_next_open(tmp_path):
    h = harness(tmp_path)
    p = buy(h, "swing")
    go(h, ist(15, 31))
    n = len(h.broker.orders)
    h.app.strategies.context("swing").exit(RELIANCE.token, "MOMENTUM_LOST")
    h.advance(5)
    assert p.state is PosState.EXITING and len(h.broker.orders) == n
    h2 = restart(h, tmp_path, ist(9, 0, day=THU))  # the decision survives the restart
    [p2] = h2.engine.active()
    assert p2.state is PosState.EXITING and not h2.broker.orders
    go(h2, ist(9, 15, day=THU), (RELIANCE, 2510.0))
    assert p2.state is PosState.CLOSED and p2.exit_reason == "STRATEGY:MOMENTUM_LOST"
    h2.risk_store.close()


# ------------------------------------------------------------------ restart
def test_restart_resumes_the_position_with_its_stop_and_target(tmp_path):
    h = harness(tmp_path)
    p = buy(h, "swing", target=Target(rr=3))
    assert h.engine.tighten_stop("swing", RELIANCE.token, 2470.0)
    h2 = restart(h, tmp_path, ist(9, 5, day=THU))
    [q] = h2.engine.active()
    assert (q.pid, q.strategy, q.open_qty, q.entry_avg) == (p.pid, "swing", p.open_qty, p.entry_avg)
    assert (q.tracker.stop, q.tracker.target, q.opened_at) == (2470.0, 2650.0, p.opened_at)
    assert h2.app.strategies.context("swing").position(RELIANCE.token).product == CNC
    go(h2, ist(9, 15, day=THU), (RELIANCE, 2505.0))
    assert [o.trigger_price for o in resting_sl(h2)] == [2470.0]
    assert "Broker position mismatch: entries blocked" not in h2.alerts.titles()
    h2.clock.set(ist(9, 25, day=THU))
    h2.tick(RELIANCE, 2505.0)
    other = buy(h2, "scalping", INFY, 1500.0)
    assert other.pid != q.pid  # ids are not reused
    for _ in range(3):
        h2.tick(RELIANCE, 2651.0)
    assert q.state is PosState.CLOSED and q.exit_reason == "TARGET"
    h2.risk_store.flush()
    assert h2.risk_store.open_positions("paper") == {}
    assert h2.risk_store.trades("2026-12-17")[0]["entry_time"].startswith("2026-12-16")
    h2.risk_store.close()


def test_intraday_positions_are_not_saved(tmp_path):
    h = harness(tmp_path)
    buy(h, "scalping")
    h.risk_store.flush()
    assert h.risk_store.open_positions("paper") == {} and h.risk_store.open_positions("live") == {}
    h.risk_store.close()


def test_position_sold_elsewhere_is_not_resumed(tmp_path, monkeypatch):
    h = harness(tmp_path)
    buy(h, "swing")
    h.risk_store.close()
    h2 = harness(tmp_path, start=ist(9, 20, day=THU))
    monkeypatch.setattr(h2.broker, "restore_position", lambda *a: None)
    h2.app.startup_checks()
    assert not h2.engine.active()
    assert "RELIANCE is no longer held as expected" in h2.alerts.titles(Level.CRITICAL)
    h2.risk_store.flush()
    assert h2.risk_store.open_positions("paper") == {}
    h2.risk_store.close()


def test_position_of_a_strategy_that_no_longer_runs_keeps_its_stop(tmp_path):
    h = harness(tmp_path)
    buy(h, "swing")
    h.risk_store.close()
    h2 = Harness(tmp_path, start=ist(9, 20, day=THU))
    h2.app.startup_checks()
    assert any("which is not running" in t for t in h2.alerts.titles(Level.WARNING))
    go(h2, ist(9, 21, day=THU), (RELIANCE, 2500.0))
    assert resting_sl(h2)
    h2.risk_store.close()


def test_the_owners_own_shares_are_never_touched(tmp_path):
    h = harness(tmp_path, start=ist(15, 9, 50))
    h.broker.set_position(INFY, 100, 1400.0, CNC)  # bought by hand for the long term
    h.app.startup_checks()
    h.risk.trip("test")
    go(h, ist(15, 10), (INFY, 1500.0))
    h.advance(40)
    assert not h.broker.orders and h.risk.block_reason != "broker position mismatch"
    assert h.app.squareoff.phase is Phase.CONFIRMED
    h.risk_store.close()


def test_daily_loss_counts_only_todays_move(tmp_path):
    """A loss carried over from yesterday must not trip today's limit, and the
    journal still gets the whole trade."""
    h = harness(tmp_path, risk={"max_daily_loss": 1000, "cooldown_seconds": 0})
    buy(h, "swing", stop=200)
    go(h, ist(15, 20), (RELIANCE, 2430.0))  # 10 shares: -700 and charges
    assert -800 < h.risk.unrealized < -700
    h.advance(60)  # the last price is saved once a minute
    h2 = restart(h, tmp_path, ist(9, 10, day=THU))
    [p] = h2.engine.active()
    go(h2, ist(9, 15, day=THU), (RELIANCE, 2390.0))  # another -400; -1100 since the entry
    assert -410 < h2.risk.unrealized < -390 and not h2.risk.state.kill
    h3 = restart(h2, tmp_path, ist(9, 30, day=THU))  # same day: yesterday's part stays excluded
    go(h3, ist(9, 31, day=THU), (RELIANCE, 2390.0))
    assert -410 < h3.risk.unrealized < -390
    h3.app.strategies.context("swing").exit(RELIANCE.token, "X")
    for _ in range(3):
        h3.tick(RELIANCE, 2390.0)
    [rec] = h3.engine.closed_trades
    assert -415 < h3.risk.state.realized < -385
    assert rec.charges == pytest.approx(round_trip_charges(
        RELIANCE, Side.BUY, 10, rec.entry_price, rec.exit_price, ChargesConfig(), delivery=True).total, abs=0.01)
    assert rec.net_pnl == pytest.approx((rec.exit_price - rec.entry_price) * 10 - rec.charges, abs=0.01)
    h3.risk_store.close()


def test_trade_ids_continue_after_a_same_day_restart(tmp_path):
    h = harness(tmp_path)
    first = buy(h, "scalping")
    h.app.strategies.context("scalping").exit(RELIANCE.token, "X")
    h.tick(RELIANCE, 2500.0)
    h.tick(RELIANCE, 2500.0)
    assert first.state is PosState.CLOSED
    h2 = restart(h, tmp_path, ist(14, 5))
    assert buy(h2, "scalping").pid == "T0002"  # T0001 would overwrite the journal row
    h2.risk_store.close()


def test_kite_broker_never_sends_a_delivery_order_as_intraday(monkeypatch):
    class Boom:
        def __getattr__(self, name):
            raise AssertionError("must not reach Kite")

    kb = KiteBroker(Boom(), FakeClock(ist(10, 0)), live=True)
    monkeypatch.setattr(kb, "_guard", lambda: None)  # even past the live guard
    with pytest.raises(BrokerError, match="CNC orders are not supported"):
        kb.place_order(OrderRequest(RELIANCE, Side.BUY, 1, OrderType.LIMIT, 2500.0, CNC))


def test_codec_refuses_unknown_classes():
    with pytest.raises(TypeError, match="not registered"):
        codec.dumps({"x": ChargesConfig()})
    bp = BrokerPosition(RELIANCE, 1, 2.0)
    with pytest.raises(TypeError):
        codec.dumps(bp)
    value = {"a": (1, 2.5, None), 3: {1, 2}, "d": ist(9, 15), "s": Side.BUY, "i": RELIANCE}
    assert codec.loads(codec.dumps(value)) == value


# ------------------------------------------------------- the ADX strategy
def mtf(tmp_path, h, profile="swing", shadow=True):
    tfs = {"swing": (15, 60, DAY_MIN), "long-term": (DAY_MIN, 10080, 43200)}[profile]
    h.store.add_instrument(RELIANCE, tfs)
    s = MtfAdxPullbackStrategy(f"mtf:{profile}", [RELIANCE.token], {
        "profile": profile, "watchlist": [{"symbol": "NSE:RELIANCE", "enabled": True}],
        "db_path": str(tmp_path / "s.sqlite"), "shadow_enabled": shadow, "shadow_variants": [{"id": "V0"}]})
    s.ready = lambda t: True
    return s, tfs


def series(tfs, candles=None):
    return dict(zip(tfs, (FixedSeries(x) for x in (candles or good_2m(), good_5m(), good_15m()))))


def start_mtf(tmp_path, h, profile="swing", candles=None):
    s, tfs = mtf(tmp_path, h, profile)
    s._rebuild = lambda ctx, t: s.series.__setitem__(t, series(tfs, candles))
    h.app.add_strategy(s)
    h.app.startup_checks()
    return s


def swing_candles():
    return [snap(c.start - timedelta(minutes=13 * (2 - i)) if i == 0 else ist(9, 45), 15, c.open, c.high, c.low, c.close,
                 sma20=c.sma20, sma200=c.sma200, adx=c.adx, plus_di=c.plus_di, minus_di=c.minus_di, atr=c.atr,
                 vwap=c.vwap, vol_sma20=c.vol_sma20) for i, c in enumerate(good_2m())]


def enter_swing(tmp_path):
    h = Harness(tmp_path, make_cfg(data_dir=str(tmp_path)), start=ist(10, 0, 2))
    s = start_mtf(tmp_path, h, candles=swing_candles())
    s._dirty.add(RELIANCE.token)
    s.on_batch_end(h.app.strategies.context(s.name))
    assert s.real.st(RELIANCE.token).phase == "SETUP"
    for px in (100.6, 101.05, 101.05):
        h.tick(RELIANCE, px)
    return h, s


def test_swing_trade_real_and_shadow_continue_after_a_restart(tmp_path):
    h, s = enter_swing(tmp_path)
    shadow = s.runners[1]
    for r in (s.real, shadow):
        assert r.st(RELIANCE.token).phase == "IN_TRADE"
    go(h, ist(15, 10), (RELIANCE, 102.0))
    for r in (s.real, shadow):  # not squared off
        assert r.st(RELIANCE.token).phase == "IN_TRADE"
    h.clock.set(ist(15, 31))
    s.db.close()
    h.risk_store.close()

    h2 = Harness(tmp_path, make_cfg(data_dir=str(tmp_path)), start=ist(9, 0, day=THU))
    s2 = start_mtf(tmp_path, h2, candles=swing_candles())
    before, after = s.real.st(RELIANCE.token).trade, s2.real.st(RELIANCE.token).trade
    assert (after.trade_id, after.entry_price, after.policy.risk) == (
        before.trade_id, before.entry_price, before.policy.risk)
    assert after.policy.ex.mfe_price == pytest.approx(before.policy.ex.mfe_price, abs=1.0)
    virtual = s2.runners[1]
    assert virtual.exec.pos[RELIANCE.token].stop == 100.05
    go(h2, ist(9, 10, day=THU), (RELIANCE, 99.0))  # pre-open price: no stop
    assert virtual.st(RELIANCE.token).phase == "IN_TRADE"
    go(h2, ist(9, 15, day=THU), (RELIANCE, 99.9))
    h2.advance(5)
    s2.db.flush()
    rows = s2.db.query("SELECT * FROM trades ORDER BY mode")
    assert [(r["mode"], r["exit_reason"], r["profile"]) for r in rows] == [
        ("REAL", "STOP_LOSS", "swing"), ("SHADOW", "STOP_LOSS", "swing")]
    assert all(r["entry_ts"][:10] == "2026-12-16" and r["exit_ts"][:10] == "2026-12-17" for r in rows)
    assert s2.progress[RELIANCE.token].completed == 1  # counted once
    assert s2.db.query("SELECT * FROM open_trades") == []
    s2.db.close()
    h2.risk_store.close()


def daily(day, i):
    """good_2m()[i] as a daily candle."""
    c = good_2m()[i]
    return snap(datetime(day.year, day.month, day.day, tzinfo=c.start.tzinfo), DAY_MIN, c.open, c.high, c.low, c.close,
                sma20=c.sma20, sma200=c.sma200, adx=c.adx, plus_di=c.plus_di, minus_di=c.minus_di, atr=c.atr,
                vwap=c.vwap, vol_sma20=c.vol_sma20)


def test_long_term_setup_from_yesterdays_candle_triggers_inside_todays_window(tmp_path):
    h = Harness(tmp_path, make_cfg(data_dir=str(tmp_path)), start=ist(9, 0, day=MON))
    s = start_mtf(tmp_path, h, "long-term", [daily(THU, 0), daily(FRI, 1)])  # Friday's candle closed while off
    st = s.real.st(RELIANCE.token)
    assert st.phase == "SETUP" and st.setup.candle.start.date() == FRI
    go(h, ist(9, 16, day=MON), (RELIANCE, 100.6))
    go(h, ist(9, 20, day=MON), (RELIANCE, 101.05))  # above the trigger, but entries start at 09:30
    assert st.phase == "SETUP"
    go(h, ist(9, 29, day=MON), (RELIANCE, 100.8))
    go(h, ist(9, 31, day=MON), (RELIANCE, 100.9), (RELIANCE, 101.05))
    assert st.phase == "IN_TRADE"
    [p] = h.engine.active()
    assert p.product == CNC and p.tracker.stop == 100.05
    go(h, ist(15, 10, day=MON), (RELIANCE, 101.5))
    assert p.state is PosState.OPEN
    # A restart on the same day doesn't trade Friday's setup a second time
    h.app.strategies.context(s.name).exit(RELIANCE.token, "X")
    for _ in range(3):
        h.tick(RELIANCE, 101.5)
    assert p.state is PosState.CLOSED
    s.db.close()
    h.risk_store.close()
    h2 = Harness(tmp_path, make_cfg(data_dir=str(tmp_path)), start=ist(15, 12, day=MON))
    s2 = start_mtf(tmp_path, h2, "long-term", [daily(THU, 0), daily(FRI, 1)])
    assert s2.real.st(RELIANCE.token).phase == "IDLE"
    s2.db.close()
    h2.risk_store.close()


def daily_runner(tmp_path, variant=None, run_mode="paper"):
    p = parse_params({"virtual_slippage_ticks": 0})
    db = StrategyDB(tmp_path / "r.sqlite", run_mode)
    r = VariantRunner(variant or VariantConfig("V0"), p, VirtualBook(ChargesConfig(), 0, lambda t, i: None), db, run_mode,
                      real=False, profile="long-term", overnight=True,
                      timeframes={"TREND": "1M", "PULLBACK": "1w", "EXECUTION": "1d"})
    v = FakeView()
    v.series[TOK][2] = [daily(THU, 0), daily(FRI, 1)]
    v.set_now(ist(15, 30, 1, day=FRI))
    return r, v, db


def test_daily_setup_ends_with_the_next_trading_day(tmp_path):
    r, v, db = daily_runner(tmp_path)
    r.on_2m_close(TOK, evaluate(r, v), v)
    assert r.st(TOK).phase == "SETUP"
    v.series[TOK][2].append(daily(MON, 0))
    v.set_now(ist(15, 30, 1, day=MON))
    r.on_2m_close(TOK, evaluate(r, v), v)
    assert r.st(TOK).setup is None or r.st(TOK).setup.candle.start.date() == MON
    db.flush()
    assert db.query("SELECT outcome FROM setups WHERE setup_start LIKE '2026-12-18%'")[0]["outcome"] == "EXPIRED"
    db.close()


def test_daily_setup_whose_low_broke_while_the_app_was_off_is_dropped(tmp_path):
    from algotrade.models import Candle
    r, v, db = daily_runner(tmp_path)
    r.catch_up(TOK, evaluate(r, v), v)
    assert r.st(TOK).phase == "SETUP"
    start = datetime(2026, 12, 21, tzinfo=ist(0, 0).tzinfo)
    v.forming[TOK] = Candle(TOK, DAY_MIN, start, 100.3, 100.9, 99.0, 100.9, 1)  # today's low so far: 99.0
    for px in (100.9, 101.05):
        r.on_tick(TOK, tick(v, TOK, px, ist(11, 0, day=MON)), v)
    assert r.st(TOK).phase == "IDLE" and not r.exec.pos
    db.close()


def test_missed_days_drop_a_saved_setup(tmp_path):
    r, v, db = daily_runner(tmp_path)
    r.on_2m_close(TOK, evaluate(r, v), v)
    db.flush()
    [text] = db.load_open("long-term").values()
    r2, v2, db2 = daily_runner(tmp_path)
    assert r2.restore(TOK, text, v2)
    v2.series[TOK][2] += [daily(MON, 0), daily(MON + timedelta(days=1), 0)]  # two candles later
    r2.catch_up(TOK, evaluate(r2, v2), v2)
    db2.flush()
    assert "MISSED_CANDLES" in db2.query("SELECT reasons FROM setups WHERE setup_start LIKE '2026-12-18%'")[0]["reasons"]
    db.close()
    db2.close()


def test_virtual_exit_decided_after_the_close_fills_at_the_next_open(tmp_path):
    r, v, db = daily_runner(tmp_path)
    r.on_2m_close(TOK, evaluate(r, v), v)
    from algotrade.models import Candle
    v.forming[TOK] = Candle(TOK, DAY_MIN, datetime(2026, 12, 21, tzinfo=ist(0, 0).tzinfo), 100.3, 100.9, 100.3, 100.9, 1)
    for px in (100.9, 101.05):
        r.on_tick(TOK, tick(v, TOK, px, ist(11, 0, day=MON), ask=px), v)
    st = r.st(TOK)
    assert st.phase == "IN_TRADE"
    v.set_now(ist(15, 30, 1, day=MON))
    r._exit(st, "MOMENTUM_LOST", 103.0, v.now())
    assert st.phase == "IN_TRADE" and st.trade.exit_waiting
    r.on_tick(TOK, tick(v, TOK, 90.0, ist(9, 5, day=date(2026, 12, 22))), v)
    assert st.phase == "IN_TRADE"  # pre-open
    r.on_tick(TOK, tick(v, TOK, 102.0, ist(9, 15, 1, day=date(2026, 12, 22)), bid=102.0), v)
    assert st.phase == "IDLE" and r.closed[0]["exit_price"] == 102.0 and r.closed[0]["exit_reason"] == "MOMENTUM_LOST"
    db.close()


# ------------------------------------------------------------------ replay
def test_long_term_replay_trades_days_and_holds():
    """Synthetic data. Daily candles decide, 15-minute bars time the entries."""
    minutes = minute_candles(1, trading_days(LAST + timedelta(days=1), 420), seed=4, drift=0.004, vol=0.5)
    kite = FakeKite(minutes)
    kite.by_interval["week"] = None
    from algotrade.marketdata.candles import resample
    kite.by_interval = {"day": resample(minutes, DAY_MIN), "week": resample(minutes, 10080),
                        "15minute": resample(minutes, 15)}
    p = parse_params({"adx_min_2m": 5, "proximity_max_atr": 5, "indicators": {
        "sma_slow": 30, "dmi_period": 3, "min_candles_2m": 30, "min_candles_5m": 10, "min_candles_15m": 6}})
    first = date(2026, 1, 5)
    bars, native = fetch_kite_history(kite, {"AAA": RELIANCE}, first, LAST, "long-term", p, NOW, min_interval_s=0)
    assert {c[0] for c in kite.calls} == {"15minute", "day", "week"}
    assert {c.timeframe for c in bars["AAA"]} == {15} and set(native["AAA"]) == {DAY_MIN, 10080, 43200}
    trades = run_replay(bars, p, [], native=native, trade_from=first, profile="long-term").trades
    assert trades
    assert all("09:30" <= r["entry_ts"][11:16] < "14:45" for r in trades)
    assert any(r["entry_ts"][:10] != r["exit_ts"][:10] for r in trades)
    for r in trades:  # entered on the trading day right after the setup candle
        days = sorted({c.start.date().isoformat() for c in bars["AAA"]})
        setup = r["details"]["setup_candle"]["start"][:10]
        assert days[days.index(setup) + 1] == r["entry_ts"][:10]
    part = [c for c in bars["AAA"] if c.start.date() < date(2026, 9, 1)]
    early = run_replay({"AAA": part}, p, [], native=native, trade_from=first, profile="long-term").trades
    done = [r for r in early if r["exit_reason"] != "END_OF_DATA"]
    key = lambda r: (r["entry_ts"], r["exit_ts"], r["exit_price"])  # no look-ahead
    assert [key(r) for r in done] == [key(r) for r in trades if r["exit_ts"] < "2026-09-01"]
