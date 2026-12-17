"""Pre-trade checks for exchange and broker restrictions. Pure functions, no I/O."""

from __future__ import annotations

import math
from collections import deque

from ..models import CNC, MIS, Instrument, InstrumentType, OrderRequest, OrderType, Side

TRADABLE_EXCHANGES = frozenset({"NSE", "BSE", "NFO", "BFO"})


class OrderValidationError(ValueError):
    pass


def round_to_tick(price: float, tick: float, side: Side | None = None) -> float:
    """Round to the instrument tick. Buys round up, sells round down, so a
    marketable limit stays marketable; None rounds to nearest."""
    if tick <= 0:
        return price
    n = price / tick
    if side is Side.BUY:
        n = math.ceil(n - 1e-9)
    elif side is Side.SELL:
        n = math.floor(n + 1e-9)
    else:
        n = round(n)
    return round(n * tick, 2)


def marketable_limit(ltp: float, side: Side, tick: float, buffer_ticks: int) -> float:
    price = ltp + side.sign * buffer_ticks * tick
    price = max(price, tick)
    return round_to_tick(price, tick, side)


def validate_order(req: OrderRequest, max_order_value: float,
                   price_band: tuple[float, float] | None = None, ref_price: float | None = None) -> None:
    inst: Instrument = req.instrument
    errors: list[str] = []
    if inst.exchange not in TRADABLE_EXCHANGES:
        errors.append(f"exchange {inst.exchange} not supported")
    if inst.is_index:
        errors.append(f"{inst.tradingsymbol} is an index and cannot be traded directly")
    if req.product == CNC:
        if inst.instrument_type is not InstrumentType.EQ or inst.exchange not in ("NSE", "BSE"):
            errors.append("CNC (delivery) orders are only for NSE and BSE shares")
    elif req.product != MIS:
        errors.append(f"product {req.product} not supported: use MIS (same day) or CNC (overnight shares)")
    if req.quantity <= 0:
        errors.append("quantity must be positive")
    if inst.lot_size > 1 and req.quantity % inst.lot_size:
        errors.append(f"quantity {req.quantity} is not a multiple of lot size {inst.lot_size}")
    if inst.freeze_qty and req.quantity > inst.freeze_qty:
        errors.append(f"quantity {req.quantity} exceeds exchange freeze limit {inst.freeze_qty}")
    if req.order_type is OrderType.LIMIT:
        if req.price is None or req.price <= 0:
            errors.append("limit order needs a positive price")
        elif abs(req.price / inst.tick_size - round(req.price / inst.tick_size)) > 1e-6:
            errors.append(f"price {req.price} is not a multiple of tick {inst.tick_size}")
        elif price_band and not (price_band[0] <= req.price <= price_band[1]):
            errors.append(f"price {req.price} outside circuit band {price_band}")
    else:
        if inst.is_stock_option:
            errors.append("market orders are blocked by Zerodha for stock options; use LIMIT")
        if not req.market_protection or req.market_protection <= 0:
            errors.append("market orders need a non-zero market protection")
    px = req.price if req.price else ref_price
    if px is not None and req.quantity * px > max_order_value:
        errors.append(f"order value {req.quantity * px:.0f} exceeds max_order_value {max_order_value:.0f}")
    if req.tag and (len(req.tag) > 20 or not req.tag.replace("_", "").replace("-", "").isalnum()):
        errors.append("tag must be <= 20 alphanumeric characters")
    if errors:
        raise OrderValidationError("; ".join(errors))


class OrderRateLimiter:
    """Sliding-window limits per second / minute / day (Kite: 10/s, 400/min, 5000/day)."""

    def __init__(self, per_second: int, per_minute: int, per_day: int):
        self.limits = ((1_000_000_000, per_second), (60_000_000_000, per_minute))
        self.per_day = per_day
        self._sent: deque[int] = deque()
        self.today = 0

    def try_acquire(self, now_ns: int) -> bool:
        while self._sent and now_ns - self._sent[0] > 60_000_000_000:
            self._sent.popleft()
        if self.today >= self.per_day:
            return False
        for window, cap in self.limits:
            if sum(1 for t in self._sent if now_ns - t < window) >= cap:
                return False
        self._sent.append(now_ns)
        self.today += 1
        return True
