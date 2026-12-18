"""Where a variant's orders go.

- ``RealExecutor``: through the execution engine (paper broker in paper mode,
  Kite in live mode), with all risk-engine checks and the broker-side
  protective stop.
- ``VirtualBook``: shadow trading. Never touches any broker. Fills are
  simulated from bid/ask (or LTP) plus configurable slippage, and charges are
  computed with the same Zerodha schedule as real trades.

Both expose the same small interface so the strategy state machine is shared.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ...codec import saved
from ...config import ChargesConfig
from ...execution.charges import round_trip_charges
from ...execution.validation import round_to_tick
from ...market_sessions import NO_GATE, EntryGate
from ...models import Direction, Instrument, Side
from ...strategy.stops import FixedStop, PriceRef, Target


@saved
@dataclass
class EntryRequest:
    token: int
    instrument: Instrument
    side: Side
    qty: int
    stop: float
    cap_r: int
    theoretical: float
    price: float  # price observed when the decision was made
    key_anchor: datetime
    now: datetime
    limit_price: float | None = None
    max_price: float | None = None
    timeout_s: float | None = None
    bid: float | None = None
    ask: float | None = None


@dataclass
class ExecState:
    status: str  # PENDING | OPEN | EXITING | CLOSED
    qty: int = 0
    entry_price: float = 0.0
    entry_time: datetime | None = None
    stop: float = 0.0
    latency: dict = field(default_factory=dict)


@dataclass
class ClosedInfo:
    filled: bool
    qty: int = 0
    entry_price: float = 0.0
    exit_price: float = 0.0
    entry_time: datetime | None = None
    exit_time: datetime | None = None
    gross: float = 0.0
    charges: float = 0.0
    net: float = 0.0
    reason: str = ""
    exit_reference: float | None = None  # price when the exit was decided (exit slippage base)
    latency: dict = field(default_factory=dict)
    stop_history: list = field(default_factory=list)
    final_stop: float | None = None


class RealExecutor:
    real = True

    def __init__(self, ctx):
        self.ctx = ctx

    def submit(self, r: EntryRequest) -> tuple[bool, str]:
        sig = self.ctx.signal(
            r.token, Direction.BULLISH if r.side is Side.BUY else Direction.BEARISH,
            FixedStop(price=r.stop, ref=PriceRef.TRADED), Target(rr=r.cap_r), quantity=r.qty,
            reason="MTF_ADX_PULLBACK", max_price=r.max_price, limit_price=r.limit_price,
            entry_timeout_s=r.timeout_s, key_anchor=r.key_anchor,
        )
        return self.ctx.submit(sig)

    def state(self, token: int) -> ExecState | None:
        p = self.ctx.position(token)
        if p is None:
            return None
        status = {"ENTERING": "PENDING", "OPEN": "OPEN", "EXITING": "EXITING"}[p.state]
        if status == "PENDING" and p.entry_filled:
            status = "PENDING"  # wait for the entry order to finish (partial fills)
        return ExecState(status, p.qty, p.entry_price, p.opened_at, p.stop)

    def move_stop(self, token: int, level: float, reason: str) -> bool:
        return self.ctx.tighten_stop(token, level)

    def exit(self, token: int, reason: str, price: float | None = None) -> bool:
        return self.ctx.exit(token, reason)

    def cancel_entry(self, token: int) -> bool:
        return self.ctx.exit(token, "ENTRY_CANCELLED")


@saved
@dataclass
class _VPos:
    req: EntryRequest
    status: str = "PENDING"
    entry_price: float = 0.0
    entry_time: datetime | None = None
    stop: float = 0.0
    expires: datetime | None = None
    exit_reference: float | None = None
    stop_history: list = field(default_factory=list)


class VirtualBook:
    """Shadow positions. One per stock per variant; nothing here can reach a broker."""

    real = False

    def __init__(self, charges: ChargesConfig, slippage_ticks: int,
                 on_closed: Callable[[int, ClosedInfo], None], gate: EntryGate = NO_GATE):
        self.charges = charges
        self.slip = slippage_ticks
        self.on_closed = on_closed
        self.gate = gate  # the market sessions entries are allowed in
        self.pos: dict[int, _VPos] = {}

    def _slip(self, inst: Instrument) -> float:
        return self.slip * inst.tick_size

    def submit(self, r: EntryRequest) -> tuple[bool, str]:
        if r.token in self.pos:
            return False, "shadow position already exists"
        closed = self.gate.blocked(r.now)
        if closed:
            return False, closed
        v = _VPos(r, stop=r.stop)
        self.pos[r.token] = v
        if r.limit_price is None:
            base = r.ask if r.ask else r.price
            fill = round_to_tick(base + self._slip(r.instrument), r.instrument.tick_size, Side.BUY)
            if r.max_price is not None and fill > r.max_price + 1e-9:
                del self.pos[r.token]
                return False, f"virtual fill {fill} beyond max entry price {r.max_price}"
            self._fill(v, fill, r.now)
        else:
            from datetime import timedelta
            v.expires = r.now + timedelta(seconds=r.timeout_s or 0)
        return True, ""

    def fill_at(self, token: int, price: float, now: datetime, add_slippage: bool = True) -> None:
        v = self.pos[token]
        px = price + (self._slip(v.req.instrument) if add_slippage else 0.0)
        self._fill(v, round_to_tick(px, v.req.instrument.tick_size, Side.BUY), now)

    def _fill(self, v: _VPos, price: float, now: datetime) -> None:
        v.status, v.entry_price, v.entry_time = "OPEN", price, now

    def check_limit(self, token: int, price: float, now: datetime) -> None:
        """Pending limit entry (retest mode): fills when the price trades at or
        through the limit; expires otherwise."""
        v = self.pos.get(token)
        if v is None or v.status != "PENDING":
            return
        if (v.expires and now >= v.expires) or self.gate.expired(now):
            self.cancel_entry(token)
            return
        if price <= v.req.limit_price:
            self._fill(v, min(price, v.req.limit_price), now)

    def state(self, token: int) -> ExecState | None:
        v = self.pos.get(token)
        if v is None:
            return None
        return ExecState(v.status, v.req.qty, v.entry_price, v.entry_time, v.stop)

    def move_stop(self, token: int, level: float, reason: str) -> bool:
        v = self.pos.get(token)
        if v is None or level <= v.stop:
            return False
        v.stop_history.append((v.req.now.isoformat(timespec="seconds"), v.stop, level, reason))
        v.stop = level
        return True

    def cancel_entry(self, token: int) -> bool:
        v = self.pos.get(token)
        if v is None or v.status != "PENDING":
            return False
        del self.pos[token]
        self.on_closed(token, ClosedInfo(False, reason="ENTRY_NOT_FILLED"))
        return True

    def exit(self, token: int, reason: str, price: float | None = None, now: datetime | None = None,
             bid: float | None = None, add_slippage: bool = True) -> bool:
        v = self.pos.get(token)
        if v is None:
            return False
        if v.status == "PENDING":
            return self.cancel_entry(token)
        inst = v.req.instrument
        base = bid if bid else price
        px = base - (self._slip(inst) if add_slippage else 0.0)
        px = round_to_tick(max(inst.tick_size, px), inst.tick_size, Side.SELL)
        qty = v.req.qty
        gross = (px - v.entry_price) * qty
        overnight = bool(v.entry_time and now and v.entry_time.date() != now.date())
        chg = round_trip_charges(inst, Side.BUY, qty, v.entry_price, px, self.charges, delivery=overnight).total
        del self.pos[token]
        self.on_closed(token, ClosedInfo(True, qty, v.entry_price, px, v.entry_time, now, round(gross, 4),
                                         round(chg, 4), round(gross - chg, 4), reason, price, {},
                                         v.stop_history, v.stop))
        return True
