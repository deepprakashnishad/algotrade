"""Broker-side protective stop orders (paper broker only; no real orders)."""

from __future__ import annotations

import os

import pytest

from algotrade.alerts import Level
from algotrade.execution.broker import BrokerError
from algotrade.execution.engine import PosState
from algotrade.execution.kite_broker import KiteBroker
from algotrade.models import BrokerPosition, Direction, OrderRequest, OrderType, Side
from algotrade.strategy.stops import FixedStop

from .conftest import RELIANCE, Harness, make_cfg

B = Direction.BULLISH


def open_long(h, price=2500.0, stop=10):
    h.tick(RELIANCE, price)
    h.signal(RELIANCE.token, B, FixedStop(points=stop))
    h.tick(RELIANCE, price)
    [p] = h.engine.active()
    return p


def sl_orders(h):
    return [o for o in h.broker.orders.values() if o.req.order_type is OrderType.SL]


def test_protective_sl_placed_after_fill_and_acknowledged(h):
    p = open_long(h)
    [sl] = sl_orders(h)
    assert sl.req.side is Side.SELL and sl.req.quantity == 10
    assert sl.req.trigger_price == 2490.0
    assert sl.req.price < sl.req.trigger_price  # limit beyond the trigger, marketable once triggered
    h.advance(6)
    assert p.live_exit.protective and p.live_exit.acked
    assert not [a for a in h.alerts.alerts if a.level is Level.CRITICAL]


def test_protective_sl_rejection_triggers_emergency_exit(h):
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.broker.reject_next = []
    orig = h.broker.place_order

    def place(req: OrderRequest):
        if req.order_type is OrderType.SL:
            raise BrokerError("SL rejected by RMS")
        return orig(req)

    h.broker.place_order = place
    h.tick(RELIANCE, 2500)
    h.advance(3)
    assert any(a.level is Level.CRITICAL and "Protective stop FAILED" in a.title for a in h.alerts.alerts)
    for _ in range(5):
        h.tick(RELIANCE, 2500)
    assert all(p.state is PosState.CLOSED for p in h.engine.positions.values())
    assert h.engine.closed_trades[-1].exit_reason == "PROTECTIVE_STOP_FAILED"


def test_unacknowledged_sl_blocks_entries_and_exits(h):
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2500)
    [p] = h.engine.active()
    # simulate the SL never being acknowledged
    sl = p.live_exit
    sl.acked = False
    h.broker._silent_ids.add(sl.order_id)
    h.advance(6)
    assert any("not acknowledged" in a.detail for a in h.alerts.alerts if a.level is Level.CRITICAL)
    assert h.risk.block_reason == "uncertain order state"
    assert p.state in (PosState.EXITING, PosState.CLOSED)


def test_stop_tighten_modifies_broker_trigger(h):
    p = open_long(h)
    h.advance(2)
    assert h.engine.tighten_stop("scripted", RELIANCE.token, 2495.0)
    sl = sl_orders(h)[0]
    assert any(m[0] == sl.order_id and m[2] == 2495.0 for m in h.broker.modifications)
    assert h.engine.active()[0].live_exit.trigger == 2495.0
    assert not h.engine.tighten_stop("scripted", RELIANCE.token, 2480.0)  # never loosened


def test_stop_hit_uses_the_resting_sl_not_a_second_order(h):
    p = open_long(h)
    h.advance(2)
    n_orders = len(h.broker.orders)
    h.tick(RELIANCE, 2489.0)
    h.advance(5)
    h.tick(RELIANCE, 2489.0)
    assert p.state is PosState.CLOSED
    # entry + one exit-side order only (the SL, possibly modified to a limit)
    assert len(h.broker.orders) == n_orders == 2


def test_restart_adopts_position_and_reuses_resting_sl(tmp_path):
    h = Harness(tmp_path)
    h.tick(RELIANCE, 2500)
    h.broker.set_position(RELIANCE, 10, 2500.0)
    sl_id = h.broker.place_order(OrderRequest(RELIANCE, Side.SELL, 10, OrderType.SL, 2485.0, "MIS", "AT1",
                                              trigger_price=2490.0))
    h.app.startup_checks()
    adopted = [p for p in h.engine.positions.values() if p.adopted]
    assert adopted and adopted[0].live_exit.order_id == sl_id
    h.advance(10)
    for _ in range(5):
        h.tick(RELIANCE, 2500)
    exit_side = [o for o in h.broker.orders.values() if o.req.side is Side.SELL]
    assert len(exit_side) == 1  # the resting SL was converted, not duplicated
    h.risk_store.close()


def test_kite_broker_refuses_orders_without_live_consent(monkeypatch):
    class Boom:
        def __getattr__(self, name):
            raise AssertionError("must not reach Kite")

    monkeypatch.delenv("ALGOTRADE_ALLOW_LIVE", raising=False)
    kb = KiteBroker(Boom(), None, live=False)
    req = OrderRequest(RELIANCE, Side.BUY, 1, OrderType.LIMIT, 2500.0, "MIS", "AT1")
    with pytest.raises(BrokerError):
        kb.place_order(req)
    kb_live_no_env = KiteBroker(Boom(), None, live=True)
    with pytest.raises(BrokerError):
        kb_live_no_env.place_order(req)


def test_aggregate_risk_and_exposure_limits(tmp_path):
    cfg = make_cfg(risk={"max_aggregate_risk": 150.0, "max_open_positions": 5})
    h = Harness(tmp_path, cfg)
    open_long(h, stop=10)  # 10 shares x 10 points = 100 risk
    from .conftest import INFY
    h.tick(INFY, 1500)
    h.signal(INFY.token, B, FixedStop(points=20))  # 5 x 20 = 100 more -> 200 > 150
    h.tick(INFY, 1500)
    assert [p.underlying.token for p in h.engine.active()] == [RELIANCE.token]
    h.risk_store.close()
