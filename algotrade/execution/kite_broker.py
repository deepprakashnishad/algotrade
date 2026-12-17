"""Live Zerodha adapter over the official ``kiteconnect`` library.

Order placement is refused unless the app config is in live mode, which in
turn needs the explicit consent environment variable (see config.py). Paper
mode uses Kite only for market data, instruments and read-only calls.

MIS only. Holding delivery (CNC) positions for real also needs the holdings API
(shares leave the day's positions after settlement), the depository's approval
to sell, and a stop that outlives the day (GTT). None of that exists here, so a
CNC order is refused rather than sent as MIS.
"""

from __future__ import annotations

import logging
import os
import queue
from datetime import date

from ..clock import Clock, to_ist
from ..config import LIVE_CONSENT_ENV, LIVE_CONSENT_VALUE
from ..models import (MIS, BrokerOrder, BrokerPosition, Instrument, InstrumentType, OrderRequest, OrderStatus, OrderType,
                      OrderUpdate, Side)
from .broker import BrokerError

log = logging.getLogger("algotrade.kite")

_TERMINAL = {"COMPLETE": OrderStatus.COMPLETE, "CANCELLED": OrderStatus.CANCELLED, "REJECTED": OrderStatus.REJECTED}


def map_status(raw: str, filled: int) -> OrderStatus:
    if raw in _TERMINAL:
        return _TERMINAL[raw]
    return OrderStatus.PARTIAL if filled > 0 else OrderStatus.OPEN


def order_update_from_kite(d: dict, mono_ns: int) -> OrderUpdate:
    filled = int(d.get("filled_quantity") or 0)
    ts = d.get("exchange_update_timestamp") or d.get("exchange_timestamp")
    if isinstance(ts, str):
        from datetime import datetime
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            ts = None
    return OrderUpdate(
        order_id=str(d["order_id"]),
        status=map_status(d.get("status", ""), filled),
        filled_qty=filled,
        avg_price=float(d.get("average_price") or 0.0),
        quantity=int(d.get("quantity") or 0),
        status_message=d.get("status_message") or "",
        recv_mono_ns=mono_ns,
        exchange_ts=to_ist(ts) if ts else None,
    )


def instrument_from_kite(d: dict, freeze_qty: dict[str, int] | None = None) -> Instrument:
    seg = d.get("segment", "")
    itype = d.get("instrument_type", "EQ")
    if seg == "INDICES":
        t = InstrumentType.INDEX
    else:
        t = InstrumentType(itype) if itype in InstrumentType._value2member_map_ else InstrumentType.EQ
    expiry = d.get("expiry") or None
    if isinstance(expiry, str):
        expiry = date.fromisoformat(expiry) if expiry else None
    name = d.get("name") or ""
    return Instrument(
        token=int(d["instrument_token"]),
        tradingsymbol=d["tradingsymbol"],
        exchange=d["exchange"],
        instrument_type=t,
        lot_size=int(d.get("lot_size") or 1),
        tick_size=float(d.get("tick_size") or 0.05),
        name=name,
        strike=float(d.get("strike") or 0.0),
        expiry=expiry,
        freeze_qty=(freeze_qty or {}).get(name),
    )


class KiteBroker:
    def __init__(self, kite, clock: Clock, live: bool):
        """``kite`` is an authenticated ``kiteconnect.KiteConnect``."""
        self.kite = kite
        self.clock = clock
        self.live = live
        self._updates: queue.Queue[OrderUpdate] = queue.Queue()

    def _guard(self) -> None:
        if not self.live or os.environ.get(LIVE_CONSENT_ENV) != LIVE_CONSENT_VALUE:
            raise BrokerError("live order placement is disabled (paper mode)")

    def place_order(self, req: OrderRequest) -> str:
        self._guard()
        if req.product != MIS:
            raise BrokerError(f"live {req.product} orders are not supported")
        k = self.kite
        kwargs = dict(
            variety=k.VARIETY_REGULAR,
            exchange=req.instrument.exchange,
            tradingsymbol=req.instrument.tradingsymbol,
            transaction_type=req.side.value,
            quantity=req.quantity,
            product=k.PRODUCT_MIS,
            order_type=_kite_type(k, req.order_type),
            validity=k.VALIDITY_DAY,
            tag=req.tag or None,
        )
        if req.order_type in (OrderType.LIMIT, OrderType.SL):
            kwargs["price"] = req.price
        else:
            kwargs["market_protection"] = req.market_protection
        if req.order_type is OrderType.SL:
            kwargs["trigger_price"] = req.trigger_price
        try:
            return str(k.place_order(**kwargs))
        except Exception as exc:
            raise BrokerError(str(exc)) from exc

    def modify_order(self, order_id: str, price: float | None = None, trigger_price: float | None = None,
                     quantity: int | None = None, order_type: OrderType | None = None) -> None:
        self._guard()
        kwargs = {}
        if price is not None:
            kwargs["price"] = price
        if trigger_price is not None:
            kwargs["trigger_price"] = trigger_price
        if quantity is not None:
            kwargs["quantity"] = quantity
        if order_type is not None:
            kwargs["order_type"] = _kite_type(self.kite, order_type)
        try:
            self.kite.modify_order(variety=self.kite.VARIETY_REGULAR, order_id=order_id, **kwargs)
        except Exception as exc:
            raise BrokerError(str(exc)) from exc

    def cancel_order(self, order_id: str) -> None:
        self._guard()
        try:
            self.kite.cancel_order(variety=self.kite.VARIETY_REGULAR, order_id=order_id)
        except Exception as exc:
            raise BrokerError(str(exc)) from exc

    # push channel: wire KiteTicker.on_order_update to this
    def on_kite_order_update(self, data: dict) -> None:
        try:
            self._updates.put(order_update_from_kite(data, self.clock.monotonic_ns()))
        except Exception:
            log.exception("bad order update %r", data)

    def drain_updates(self) -> list[OrderUpdate]:
        out = []
        while True:
            try:
                out.append(self._updates.get_nowait())
            except queue.Empty:
                return out

    def order_status(self, order_ids: list[str]) -> list[OrderUpdate]:
        want = set(order_ids)
        try:
            orders = self.kite.orders()
        except Exception as exc:
            raise BrokerError(str(exc)) from exc
        now = self.clock.monotonic_ns()
        return [order_update_from_kite(o, now) for o in orders if str(o["order_id"]) in want]

    def positions(self) -> list[BrokerPosition]:
        try:
            net = self.kite.positions()["net"]
        except Exception as exc:
            raise BrokerError(str(exc)) from exc
        out = []
        for p in net:
            inst = instrument_from_kite({**p, "instrument_type": _guess_type(p["tradingsymbol"], p["exchange"])})
            out.append(BrokerPosition(inst, int(p["quantity"]), float(p.get("average_price") or 0.0),
                                      p.get("product", ""), float(p.get("realised") or 0.0),
                                      float(p.get("last_price") or 0.0)))
        return out

    def ltp(self, instruments: list[Instrument]) -> dict[int, float]:
        if not instruments:
            return {}
        try:
            data = self.kite.ltp([i.key for i in instruments])
        except Exception as exc:
            raise BrokerError(str(exc)) from exc
        return {int(v["instrument_token"]): float(v["last_price"]) for v in data.values()}

    def open_orders(self) -> list[BrokerOrder]:
        try:
            orders = self.kite.orders()
        except Exception as exc:
            raise BrokerError(str(exc)) from exc
        out = []
        for o in orders:
            filled = int(o.get("filled_quantity") or 0)
            st = map_status(o.get("status", ""), filled)
            if st.terminal:
                continue
            ot = {"LIMIT": OrderType.LIMIT, "MARKET": OrderType.MARKET, "SL": OrderType.SL}.get(o.get("order_type"))
            if ot is None:
                continue
            out.append(BrokerOrder(str(o["order_id"]), o["exchange"], o["tradingsymbol"],
                                   Side(o["transaction_type"]), int(o["quantity"]), filled, ot,
                                   float(o.get("price") or 0) or None, float(o.get("trigger_price") or 0) or None,
                                   st, o.get("tag") or ""))
        return out

    def today_entry_count(self, tag_prefix: str = "AT") -> int:
        """Entries we made today according to the broker (for restart reconciliation).
        Counts filled orders with our tag that opened exposure; approximated as
        half of our completed tagged orders (each trade = entry + exit)."""
        try:
            orders = self.kite.orders()
        except Exception as exc:
            raise BrokerError(str(exc)) from exc
        done = [o for o in orders if (o.get("tag") or "").startswith(tag_prefix) and int(o.get("filled_quantity") or 0) > 0]
        return (len(done) + 1) // 2


def _kite_type(k, ot: OrderType) -> str:
    return {OrderType.LIMIT: k.ORDER_TYPE_LIMIT, OrderType.MARKET: k.ORDER_TYPE_MARKET,
            OrderType.SL: k.ORDER_TYPE_SL}[ot]


def _guess_type(symbol: str, exchange: str) -> str:
    if exchange in ("NFO", "BFO"):
        if symbol.endswith("CE"):
            return "CE"
        if symbol.endswith("PE"):
            return "PE"
        return "FUT"
    return "EQ"
