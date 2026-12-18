from algotrade.alerts import Level
from algotrade.execution.engine import PosState
from algotrade.models import Direction, OrderStatus, Side
from algotrade.strategy.options import OptionExecution
from algotrade.strategy.stops import FixedStop, PriceRef, Target, TrailingStop

from .conftest import INFY, NIFTY, RELIANCE

B, S = Direction.BULLISH, Direction.BEARISH


def open_long(h, price=2500.0, stop=10, target=None):
    h.tick(RELIANCE, price)
    h.signal(RELIANCE.token, B, FixedStop(points=stop), Target(rr=target) if target else None)
    h.tick(RELIANCE, price)
    [p] = h.engine.active()
    return p


def test_entry_fills_and_stop_exit_books_net_pnl(h):
    p = open_long(h)
    assert p.state is PosState.OPEN and p.open_qty == 10
    assert p.entry_avg == 2500.0 and p.tracker.stop == 2490.0
    assert h.risk.state.trades == 1
    h.tick(RELIANCE, 2495)
    assert p.state is PosState.OPEN
    h.tick(RELIANCE, 2489.5)  # stop hit -> marketable limit sell fills
    assert p.state is PosState.CLOSED and p.exit_reason == "STOP"
    rec = h.engine.closed_trades[-1]
    assert rec.gross_pnl == round((p.exit_avg - 2500) * 10, 2)
    assert rec.charges > 0 and rec.net_pnl == round(rec.gross_pnl - rec.charges, 2)
    assert abs(h.risk.state.realized - rec.net_pnl) < 0.01
    assert h.strat.closed and h.strat.closed[0][2] == "STOP"
    assert "signal_to_order_ms" in h.engine.latency.summary()
    assert "order_to_fill_ms" in h.engine.latency.summary()


def test_risk_reward_target(h):
    p = open_long(h, stop=10, target=2)
    assert p.tracker.target == 2520.0
    h.tick(RELIANCE, 2519)
    assert p.state is PosState.OPEN
    h.tick(RELIANCE, 2520.5)
    assert p.state is PosState.CLOSED and p.exit_reason == "TARGET"
    assert h.engine.closed_trades[-1].gross_pnl > 0


def test_bearish_equity_is_short_sell(h):
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, S, FixedStop(points=10), Target(points=20))
    h.tick(RELIANCE, 2500)
    [p] = h.engine.active()
    assert p.side is Side.SELL and p.tracker.stop == 2510 and p.tracker.target == 2480
    h.tick(RELIANCE, 2479)
    assert p.state is PosState.CLOSED and h.engine.closed_trades[-1].gross_pnl > 0


def test_trailing_stop_exit(h):
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, B, TrailingStop(initial_points=10, trail_points=5, activate_after_points=5))
    h.tick(RELIANCE, 2500)
    [p] = h.engine.active()
    h.tick(RELIANCE, 2512)
    assert p.tracker.stop == 2507
    h.tick(RELIANCE, 2508)
    assert p.state is PosState.OPEN
    h.tick(RELIANCE, 2506.9)
    assert p.state is PosState.CLOSED and h.engine.closed_trades[-1].gross_pnl > 0


def test_duplicate_signal_rejected(h):
    h.tick(RELIANCE, 2500)
    sig_args = (RELIANCE.token, B, FixedStop(points=10))
    h.strat.queue.append(lambda ctx, t: ctx.signal(*sig_args, candle=ctx.forming(RELIANCE.token, 1)))
    h.strat.queue.append(lambda ctx, t: ctx.signal(*sig_args, candle=ctx.forming(RELIANCE.token, 1)))
    h.tick(RELIANCE, 2500)
    assert len(h.engine.positions) == 1
    assert h.engine.rejections[-1][1] == "duplicate signal"


def test_averaging_disabled_same_instrument_any_direction(h):
    open_long(h)
    h.clock.advance(120)  # past cooldown
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2501)
    h.signal(RELIANCE.token, S, FixedStop(points=10))
    h.tick(RELIANCE, 2502)
    assert len(h.engine.positions) == 1
    assert all("averaging" in r for _, r in h.engine.rejections[-2:])


def test_partial_fill_then_timeout_keeps_partial_position(tmp_path):
    from .conftest import Harness, make_cfg

    h = Harness(tmp_path, make_cfg(paper={"slippage_ticks": 0, "partial_fill_ratio": 0.3}))
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2500)
    [p] = h.engine.active()
    assert p.state is PosState.ENTERING and p.open_qty == 3
    h.broker.fills_enabled = False  # remaining quantity never fills
    h.advance(11)
    assert p.entry.status is OrderStatus.CANCELLED
    assert p.state is PosState.OPEN and p.open_qty == 3
    h.broker.fills_enabled = True
    for _ in range(3):  # exit also fills in chunks
        h.tick(RELIANCE, 2489)
    assert p.state is PosState.CLOSED and p.exit_filled == 3
    assert h.engine.closed_trades[-1].qty == 3


def test_stop_hit_while_entry_partially_filled_cancels_rest_and_exits(tmp_path):
    from .conftest import Harness, make_cfg

    h = Harness(tmp_path, make_cfg(paper={"slippage_ticks": 0, "partial_fill_ratio": 0.5}))
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2500)
    [p] = h.engine.active()
    assert p.open_qty == 5 and p.entry_live
    h.broker.fills_enabled = False  # nothing fills while the stop triggers
    h.tick(RELIANCE, 2480)
    assert p.state is PosState.EXITING
    assert p.entry.status is OrderStatus.CANCELLED  # unfilled entry remainder cancelled first
    assert p.exits[0].quantity == 5  # exit sized to what actually filled
    h.broker.fills_enabled = True
    h.tick(RELIANCE, 2480)
    h.advance(4)  # SL limit (2489) is above the market: converted after the grace period
    h.tick(RELIANCE, 2480)
    h.tick(RELIANCE, 2480)
    assert p.state is PosState.CLOSED and p.exit_filled == 5 and p.entry_filled == 5


def test_rejected_entry_releases_slot_and_alerts(h):
    h.tick(RELIANCE, 2500)
    h.broker.reject_next.append("RMS: margin exceeds")
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2500)
    [p] = h.engine.positions.values()
    assert p.state is PosState.CLOSED and p.entry_filled == 0
    assert h.risk.state.trades == 0 and h.risk.pending_entries == 0
    assert any("Entry rejected" in t for t in h.alerts.titles(Level.WARNING))
    assert not h.engine.active()


def test_unfilled_exit_is_repriced_and_alerts_when_stuck(tmp_path):
    from .conftest import Harness, make_cfg

    h = Harness(tmp_path, make_cfg(execution={"exit_retry_s": 2, "exit_max_attempts": 2}))
    p = open_long(h)
    h.broker.fills_enabled = False
    h.tick(RELIANCE, 2485)
    assert p.state is PosState.EXITING
    [sl] = p.exits
    assert sl.protective
    h.advance(10)
    # still ONE exit order: the protective SL was converted and re-priced by modification
    assert len(p.exits) == 1 and sl.converted and not sl.status.terminal
    prices = [m[1] for m in h.broker.modifications if m[0] == sl.order_id and m[1] is not None]
    assert len(prices) >= 3 and prices == sorted(prices, reverse=True)  # each more aggressive
    assert prices[-1] < 2485 * 0.99  # last resort far through the market
    assert any("still not filled" in t for t in h.alerts.titles(Level.CRITICAL))
    h.broker.fills_enabled = True
    h.tick(RELIANCE, 2484)
    h.advance(1)
    assert p.state is PosState.CLOSED


def test_bullish_index_signal_executes_atm_call(h):
    h.tick(NIFTY, 24260)
    ce = h.opt(24250, "CE")
    h.tick(ce, 120.0, advance=0)
    h.signal(NIFTY.token, B, FixedStop(points=30), execution=OptionExecution())
    h.tick(NIFTY, 24260)
    [p] = h.engine.active()
    assert p.traded == ce and p.side is Side.BUY and p.open_qty == 75
    h.tick(NIFTY, 24225)  # underlying stop at 24230
    assert p.state is PosState.CLOSED and p.exit_reason == "STOP"


def test_bearish_index_signal_buys_itm_put_with_premium_stop(h):
    h.tick(NIFTY, 24260)
    pe = h.opt(24300, "PE")  # 1 strike ITM for a put
    h.tick(pe, 100.0, advance=0)
    h.signal(NIFTY.token, S, FixedStop(percent=20, ref=PriceRef.TRADED), execution=OptionExecution(moneyness=1))
    h.tick(NIFTY, 24260)
    [p] = h.engine.active()
    assert p.traded == pe and p.side is Side.BUY
    assert p.tracker.stop == 80.0  # 20% below the actual fill on the premium
    h.tick(pe, 79.0)
    assert p.state is PosState.CLOSED


def test_index_cannot_trade_as_equity(h):
    h.tick(NIFTY, 24260)
    h.signal(NIFTY.token, B, FixedStop(points=30))
    h.tick(NIFTY, 24260)
    assert not h.engine.positions
    assert "OptionExecution" in h.engine.rejections[-1][1]


def test_stop_on_wrong_side_rejected(h):
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, B, FixedStop(price=2510))
    h.tick(RELIANCE, 2500)
    assert not h.engine.positions
    assert "losing side" in h.engine.rejections[-1][1]


def test_stale_data_blocks_entry(h):
    h.tick(RELIANCE, 2500)
    h.clock.advance(31)
    h.signal(INFY.token, B, FixedStop(points=10))
    h.tick(INFY, 1500, advance=0)  # INFY fresh
    # RELIANCE now stale, but the INFY entry is fine
    assert len(h.engine.positions) == 1
    h.clock.advance(120)
    h.strat.queue.append(lambda ctx, t: ctx.signal(RELIANCE.token, B, FixedStop(points=10)))
    h.tick(INFY, 1500, advance=0)
    assert "stale" in h.engine.rejections[-1][1]


def test_strategy_can_tighten_but_not_loosen(h):
    p = open_long(h)
    ctx = h.app.strategies.context("scripted")
    assert ctx.tighten_stop(RELIANCE.token, 2495)
    assert p.tracker.stop == 2495
    assert not ctx.tighten_stop(RELIANCE.token, 2480)
    assert p.tracker.stop == 2495


def test_no_entry_outside_the_min_and_max_price(h):
    """``min_price`` refuses an entry too near the stop, ``max_price`` one too far, both sides."""
    for direction, kw in ((B, {"min_price": 2501.0}), (B, {"max_price": 2499.0}),
                          (S, {"min_price": 2499.0}), (S, {"max_price": 2501.0})):
        h.tick(RELIANCE, 2500.0)
        h.signal(RELIANCE.token, direction, FixedStop(points=10), **kw)
        h.tick(RELIANCE, 2500.0)
        assert not h.engine.active(), (direction, kw)
    h.signal(RELIANCE.token, B, FixedStop(points=10), min_price=2499.0, max_price=2501.0)
    h.tick(RELIANCE, 2500.0)
    assert len(h.engine.active()) == 1
