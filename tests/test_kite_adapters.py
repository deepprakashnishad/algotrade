"""Pure conversion logic of the Kite adapters (no network)."""

from datetime import datetime

import pytest

from algotrade.clock import FakeClock
from algotrade.execution.broker import BrokerError
from algotrade.execution.kite_broker import KiteBroker, instrument_from_kite, map_status, order_update_from_kite
from algotrade.marketdata.kite_feed import tick_from_kite
from algotrade.models import InstrumentType, OrderRequest, OrderStatus, OrderType, Side

from .conftest import RELIANCE, ist


def test_status_mapping():
    assert map_status("COMPLETE", 10) is OrderStatus.COMPLETE
    assert map_status("OPEN", 0) is OrderStatus.OPEN
    assert map_status("OPEN", 5) is OrderStatus.PARTIAL
    assert map_status("TRIGGER PENDING", 0) is OrderStatus.OPEN
    assert map_status("CANCELLED", 5) is OrderStatus.CANCELLED
    u = order_update_from_kite({"order_id": 123, "status": "OPEN", "filled_quantity": 3, "average_price": 101.5,
                                "quantity": 10, "exchange_update_timestamp": "2026-12-16 09:30:01"}, 7)
    assert (u.order_id, u.status, u.filled_qty, u.avg_price) == ("123", OrderStatus.PARTIAL, 3, 101.5)
    assert u.exchange_ts == ist(9, 30, 1)


def test_tick_and_instrument_conversion():
    t = tick_from_kite({"instrument_token": 1, "last_price": 10.5, "volume_traded": 99,
                        "exchange_timestamp": datetime(2026, 12, 16, 9, 30)}, 5)
    assert t.ltp == 10.5 and t.volume == 99 and t.exchange_ts == ist(9, 30) and t.recv_mono_ns == 5
    assert tick_from_kite({"instrument_token": 1, "last_price": 1}, 0) is None
    i = instrument_from_kite({"instrument_token": 9, "tradingsymbol": "NIFTY26DEC24250CE", "exchange": "NFO",
                              "segment": "NFO-OPT", "instrument_type": "CE", "lot_size": 75, "tick_size": 0.05,
                              "name": "NIFTY", "strike": 24250, "expiry": "2026-12-22"})
    assert i.is_option and i.lot_size == 75 and i.expiry.isoformat() == "2026-12-22"
    idx = instrument_from_kite({"instrument_token": 256265, "tradingsymbol": "NIFTY 50", "exchange": "NSE",
                                "segment": "INDICES", "instrument_type": "EQ"})
    assert idx.instrument_type is InstrumentType.INDEX


def test_kite_broker_refuses_orders_in_paper_mode():
    class Boom:
        def __getattr__(self, name):
            raise AssertionError("must not touch Kite")

    b = KiteBroker(Boom(), FakeClock(ist(9, 30)), live=False)
    with pytest.raises(BrokerError, match="disabled"):
        b.place_order(OrderRequest(RELIANCE, Side.BUY, 1, OrderType.LIMIT, 100.0))
