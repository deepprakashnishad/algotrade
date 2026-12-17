"""Simulated broker for paper trading. Fills against live LTPs from the market
data store with configurable slippage and partial fills. Never touches Kite's
order APIs, so it is safe to run during development."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from ..clock import Clock
from ..models import (CNC, MIS, BrokerOrder, BrokerPosition, Instrument, OrderRequest, OrderStatus, OrderType, OrderUpdate, Side,
                      Tick)
from .broker import BrokerError


@dataclass
class _PaperOrder:
    order_id: str
    req: OrderRequest
    price: float | None
    status: OrderStatus = OrderStatus.OPEN
    filled: int = 0
    value: float = 0.0
    message: str = ""
    trigger: float | None = None
    triggered: bool = True
    order_type: OrderType = OrderType.LIMIT

    @property
    def avg(self) -> float:
        return self.value / self.filled if self.filled else 0.0

    @property
    def remaining(self) -> int:
        return self.req.quantity - self.filled


class PaperBroker:
    def __init__(self, ltp_source, clock: Clock, slippage_ticks: int = 1, partial_fill_ratio: float = 1.0):
        """``ltp_source(token) -> float | None`` (normally MarketDataStore.ltp)."""
        self._ltp = ltp_source
        self.clock = clock
        self.slippage_ticks = slippage_ticks
        self.partial_fill_ratio = partial_fill_ratio
        self._ids = itertools.count(1)
        self.orders: dict[str, _PaperOrder] = {}
        self._updates: list[OrderUpdate] = []
        self._pos: dict[tuple[int, str], list] = {}  # (token, product) -> [instrument, net_qty, buy_val, buy_qty, sell_val, sell_qty]
        # failure injection (tests / drills)
        self.reject_next: list[str] = []
        self.fills_enabled = True
        self.fail_positions = False
        self.reject_modify: str | None = None
        self.silent = False  # accept orders but never acknowledge them (uncertain state drills)
        self.placed: list[OrderRequest] = []
        self.modifications: list[tuple] = []
        self._silent_ids: set[str] = set()

    # ---- Broker protocol --------------------------------------------------
    def place_order(self, req: OrderRequest) -> str:
        oid = f"P{next(self._ids):06d}"
        self.placed.append(req)
        o = _PaperOrder(oid, req, req.price, trigger=req.trigger_price, order_type=req.order_type,
                        triggered=req.order_type is not OrderType.SL)
        self.orders[oid] = o
        if self.reject_next:
            o.status, o.message = OrderStatus.REJECTED, self.reject_next.pop(0)
            self._emit(o)
            return oid
        if self.silent:
            self._silent_ids.add(oid)
            return oid
        self._emit(o)
        self._try_fill(o)
        return oid

    def modify_order(self, order_id: str, price: float | None = None, trigger_price: float | None = None,
                     quantity: int | None = None, order_type: OrderType | None = None) -> None:
        o = self._get(order_id)
        if o.status.terminal:
            raise BrokerError(f"order {order_id} is {o.status.value}")
        if self.reject_modify:
            raise BrokerError(self.reject_modify)
        if price is not None:
            o.price = price
        if trigger_price is not None:
            o.trigger = trigger_price
        if quantity is not None:
            if quantity < o.filled:
                raise BrokerError("quantity below filled quantity")
            o.req = OrderRequest(o.req.instrument, o.req.side, quantity, o.req.order_type, o.price, o.req.product,
                                 o.req.tag, o.req.market_protection, o.trigger)
        if order_type is not None and order_type is not o.order_type:
            o.order_type = order_type
            o.triggered = order_type is not OrderType.SL or o.triggered
        self.modifications.append((order_id, price, trigger_price, quantity, order_type))
        self._emit(o)
        self._try_fill(o)

    def cancel_order(self, order_id: str) -> None:
        o = self._get(order_id)
        if o.status.terminal:
            raise BrokerError(f"order {order_id} is {o.status.value}")
        o.status = OrderStatus.CANCELLED
        self._emit(o)

    def drain_updates(self) -> list[OrderUpdate]:
        out, self._updates = self._updates, []
        return out

    def order_status(self, order_ids: list[str]) -> list[OrderUpdate]:
        return [self._update(self.orders[i]) for i in order_ids if i in self.orders and i not in self._silent_ids]

    def positions(self) -> list[BrokerPosition]:
        if self.fail_positions:
            raise BrokerError("simulated positions API failure")
        out = []
        for (_, product), (inst, net, bv, bq, sv, sq) in self._pos.items():
            closed = min(bq, sq)
            realised = (sv / sq - bv / bq) * closed if closed else 0.0
            avg = (bv / bq if net > 0 else sv / sq) if net else 0.0
            out.append(BrokerPosition(inst, net, avg, product, realised, self._ltp(inst.token) or 0.0))
        return out

    def ltp(self, instruments: list[Instrument]) -> dict[int, float]:
        return {i.token: p for i in instruments if (p := self._ltp(i.token)) is not None}

    def open_orders(self) -> list[BrokerOrder]:
        return [BrokerOrder(o.order_id, o.req.instrument.exchange, o.req.instrument.tradingsymbol, o.req.side,
                            o.req.quantity, o.filled, o.order_type, o.price, o.trigger, o.status, o.req.tag)
                for o in self.orders.values() if not o.status.terminal]

    # ---- simulation ---------------------------------------------------------
    def on_tick(self, tick: Tick) -> None:
        for o in list(self.orders.values()):
            if not o.status.terminal and o.req.instrument.token == tick.token:
                self._try_fill(o)

    def _try_fill(self, o: _PaperOrder) -> None:
        if not self.fills_enabled or o.status.terminal:
            return
        ltp = self._ltp(o.req.instrument.token)
        if ltp is None:
            return
        side, tick = o.req.side, o.req.instrument.tick_size
        if not o.triggered:
            if (side is Side.SELL and ltp <= o.trigger) or (side is Side.BUY and ltp >= o.trigger):
                o.triggered = True
            else:
                return
        px = ltp + side.sign * self.slippage_ticks * tick
        if o.order_type in (OrderType.LIMIT, OrderType.SL):
            if (side is Side.BUY and ltp > o.price) or (side is Side.SELL and ltp < o.price):
                return
            px = min(px, o.price) if side is Side.BUY else max(px, o.price)
        lot = o.req.instrument.lot_size
        qty = o.remaining
        if self.partial_fill_ratio < 1.0:
            qty = max(lot, int(math.ceil(o.req.quantity * self.partial_fill_ratio / lot)) * lot)
            qty = min(qty, o.remaining)
        o.filled += qty
        o.value += qty * px
        o.status = OrderStatus.COMPLETE if o.remaining == 0 else OrderStatus.PARTIAL
        self._book(o.req.instrument, side, qty, px, o.req.product)
        self._emit(o)

    def _book(self, inst: Instrument, side: Side, qty: int, px: float, product: str = MIS) -> None:
        p = self._pos.setdefault((inst.token, product), [inst, 0, 0.0, 0, 0.0, 0])
        p[1] += side.sign * qty
        if side is Side.BUY:
            p[2] += qty * px
            p[3] += qty
        else:
            p[4] += qty * px
            p[5] += qty

    def end_of_day(self) -> None:
        """Every order is valid for one day, like at Zerodha: the rest is cancelled at the close."""
        for o in self.orders.values():
            if not o.status.terminal:
                o.status, o.message = OrderStatus.CANCELLED, "day order expired at the close"
                self._emit(o)

    def restore_position(self, inst: Instrument, net_qty: int, avg: float) -> None:
        """Put back a position held overnight: this broker only exists in memory."""
        self.set_position(inst, net_qty, avg, CNC)

    def set_position(self, inst: Instrument, net_qty: int, avg: float, product: str = MIS) -> None:
        """Seed a position (e.g. to simulate a restart with an open trade)."""
        side = Side.BUY if net_qty > 0 else Side.SELL
        self._book(inst, side, abs(net_qty), avg, product)

    def _get(self, oid: str) -> _PaperOrder:
        if oid not in self.orders:
            raise BrokerError(f"unknown order {oid}")
        return self.orders[oid]

    def _update(self, o: _PaperOrder) -> OrderUpdate:
        return OrderUpdate(o.order_id, o.status, o.filled, o.avg, o.req.quantity, o.message,
                           self.clock.monotonic_ns(), self.clock.now())

    def _emit(self, o: _PaperOrder) -> None:
        self._updates.append(self._update(o))
