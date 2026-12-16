"""Execution engine: turns Signals into orders, tracks real fills, manages
stops/targets and exits, and books P&L net of charges.

Design notes
- Single-threaded: called from the app's event loop only, so no locks.
- The hot path (signal -> order) does no disk I/O; journaling is queued to a
  background writer by the risk store.
- Fills are taken from broker order updates (cumulative filled qty / average
  price), never assumed. Partial fills become positions of the filled size.
- Exits are marketable limit orders that are re-priced until filled, with
  alerts if they keep failing. Positions are only "closed" when exit fills
  account for every filled entry unit.
"""

from __future__ import annotations

import enum
import itertools
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ..alerts import Alert, Alerter, Level
from ..clock import Clock
from ..config import AppConfig, InstrumentConfig
from ..latency import LatencyStats
from ..marketdata.store import MarketDataStore
from ..models import (BrokerPosition, Direction, Instrument, OrderRequest, OrderStatus, OrderType,
                      OrderUpdate, Side, Tick, TradeRecord)
from ..risk.manager import RiskManager
from ..strategy.base import PositionView, Signal
from ..strategy.options import EquityExecution, NoContract, OptionChain, OptionExecution
from ..strategy.stops import FixedStop, InvalidStop, PriceRef, StopTracker
from .broker import Broker, BrokerError
from .charges import round_trip_charges
from .validation import OrderRateLimiter, OrderValidationError, marketable_limit, validate_order

log = logging.getLogger("algotrade.execution")


class PosState(str, enum.Enum):
    ENTERING = "ENTERING"
    OPEN = "OPEN"
    EXITING = "EXITING"
    CLOSED = "CLOSED"


@dataclass
class TrackedOrder:
    order_id: str
    purpose: str  # ENTRY | EXIT
    side: Side
    quantity: int
    price: float | None
    sent_ns: int
    status: OrderStatus = OrderStatus.OPEN
    filled: int = 0
    avg: float = 0.0
    last_action_ns: int = 0
    message: str = ""


@dataclass
class ManagedPosition:
    pid: str
    strategy: str
    underlying: Instrument
    traded: Instrument
    side: Side  # entry side on the traded instrument
    direction: Direction
    signal: Signal | None
    requested_qty: int
    signal_traded_price: float  # traded-instrument LTP when the signal fired (slippage base)
    state: PosState = PosState.ENTERING
    entry: TrackedOrder | None = None
    exits: list[TrackedOrder] = field(default_factory=list)
    entry_filled: int = 0
    entry_value: float = 0.0
    exit_filled: int = 0
    exit_value: float = 0.0
    tracker: StopTracker | None = None
    tracker_ref: PriceRef = PriceRef.UNDERLYING
    exit_reason: str = ""
    exit_attempts: int = 0
    opened_at: datetime | None = None
    closed_at: datetime | None = None
    adopted: bool = False

    @property
    def open_qty(self) -> int:
        return self.entry_filled - self.exit_filled

    @property
    def entry_avg(self) -> float:
        return self.entry_value / self.entry_filled if self.entry_filled else 0.0

    @property
    def exit_avg(self) -> float:
        return self.exit_value / self.exit_filled if self.exit_filled else 0.0

    @property
    def entry_live(self) -> bool:
        return self.entry is not None and not self.entry.status.terminal

    @property
    def live_exit(self) -> TrackedOrder | None:
        return next((o for o in self.exits if not o.status.terminal), None)

    @property
    def ref_token(self) -> int:
        return self.underlying.token if self.tracker_ref is PriceRef.UNDERLYING else self.traded.token


class SignalRejected(Exception):
    pass


class ExecutionEngine:
    def __init__(
        self,
        cfg: AppConfig,
        store: MarketDataStore,
        broker: Broker,
        risk: RiskManager,
        clock: Clock,
        alerter: Alerter,
        chain: OptionChain | None = None,
        instrument_cfg: dict[int, InstrumentConfig] | None = None,
        subscribe: Callable[[Instrument], None] | None = None,
        on_closed: Callable[[ManagedPosition, float], None] | None = None,
    ):
        self.cfg = cfg
        self.ex = cfg.execution
        self.store = store
        self.broker = broker
        self.risk = risk
        self.clock = clock
        self.alerter = alerter
        self.chain = chain
        self.instrument_cfg = instrument_cfg or {}
        self.subscribe = subscribe or (lambda inst: None)
        self.on_closed = on_closed or (lambda pos, pnl: None)
        self.latency = LatencyStats()
        self.limiter = OrderRateLimiter(self.ex.max_orders_per_second, self.ex.max_orders_per_minute,
                                        self.ex.max_orders_per_day)
        self.positions: dict[str, ManagedPosition] = {}
        self._by_order: dict[str, tuple[ManagedPosition, TrackedOrder]] = {}
        self._seen_signals: set[str] = set()
        self._ids = itertools.count(1)
        self.rejections: list[tuple[str, str]] = []  # (signal key, reason)
        self.closed_trades: list[TradeRecord] = []

    # ======================================================================
    # Queries
    # ======================================================================
    def active(self) -> list[ManagedPosition]:
        return [p for p in self.positions.values() if p.state is not PosState.CLOSED]

    def has_live_orders(self) -> bool:
        return any(not o.status.terminal for _, o in self._by_order.values())

    def unrealized(self) -> float:
        """Mark-to-market of open quantity at LTP, minus estimated exit-side charges."""
        total = 0.0
        for p in self.active():
            q = p.open_qty
            ltp = self.store.ltp(p.traded.token)
            if q > 0 and ltp is not None:
                gross = (ltp - p.entry_avg) * q * p.side.sign
                chg = round_trip_charges(p.traded, p.side, q, p.entry_avg, ltp, self.cfg.charges).total
                total += gross - chg
        return total

    # ExecutionPort for strategies --------------------------------------
    def views(self, strategy: str | None = None) -> list[PositionView]:
        out = []
        for p in self.active():
            if strategy is None or p.strategy == strategy:
                out.append(PositionView(p.strategy, p.underlying.token, p.traded, p.direction, p.open_qty,
                                        p.entry_avg, p.tracker.stop if p.tracker else 0.0,
                                        p.tracker.target if p.tracker else None))
        return out

    def tighten_stop(self, strategy: str, underlying_token: int, level: float) -> bool:
        for p in self.active():
            if p.strategy == strategy and p.underlying.token == underlying_token and p.tracker:
                return p.tracker.tighten(level)
        return False

    def exit_position(self, strategy: str, underlying_token: int, reason: str) -> bool:
        for p in self.active():
            if p.strategy == strategy and p.underlying.token == underlying_token:
                self.begin_exit(p, f"STRATEGY:{reason}")
                return True
        return False

    # ======================================================================
    # Entry path (latency-sensitive)
    # ======================================================================
    def on_signal(self, sig: Signal) -> ManagedPosition | None:
        try:
            return self._enter(sig)
        except SignalRejected as exc:
            self.rejections.append((sig.key, str(exc)))
            log.info("signal %s rejected: %s", sig.key, exc)
            return None

    def _enter(self, sig: Signal) -> ManagedPosition:
        if sig.key in self._seen_signals:
            raise SignalRejected("duplicate signal")
        self._seen_signals.add(sig.key)
        now = self.clock.now()
        mono = self.clock.monotonic_ns()

        underlying = self.store.instruments.get(sig.token)
        if underlying is None:
            raise SignalRejected(f"unknown instrument {sig.token}")
        icfg = self.instrument_cfg.get(sig.token)
        u_ltp = self.store.ltp(sig.token)
        if u_ltp is None:
            raise SignalRejected("no price for signal instrument")

        traded, side, qty = self._resolve(sig, underlying, icfg, u_ltp, now)

        # ---- risk gate (includes no-averaging and data-health checks) ----
        reason = self.risk.check_entry(
            now=now,
            open_positions=len(self.active()),
            pending_entries=self.risk.pending_entries,
            averaging=self._would_average(underlying, traded),
            unrealized=self.unrealized(),
        )
        if reason:
            raise SignalRejected(reason)
        ok, why = self.store.health.entries_allowed([underlying.token], mono)
        if not ok:
            raise SignalRejected(why)

        t_ltp = self.store.ltp(traded.token)
        if t_ltp is None:
            try:
                t_ltp = self.broker.ltp([traded]).get(traded.token)
            except BrokerError as exc:
                raise SignalRejected(f"no price for {traded.tradingsymbol}: {exc}")
            if t_ltp is None:
                raise SignalRejected(f"no price for {traded.tradingsymbol}")

        # ---- stop/target sanity, using signal-time prices ----
        ref = sig.stop.ref
        tracker = None
        if ref is PriceRef.UNDERLYING:
            try:
                tracker = StopTracker(sig.stop, u_ltp, sig.direction.sign, sig.target)
            except InvalidStop as exc:
                raise SignalRejected(str(exc))
        else:
            try:  # validate now; rebuilt from the actual fill price later
                StopTracker(sig.stop, t_ltp, side.sign, sig.target)
            except InvalidStop as exc:
                raise SignalRejected(str(exc))

        # ---- build + validate the order ----
        if self.ex.entry_order_type == "MARKET" and not traded.is_stock_option:
            req = OrderRequest(traded, side, qty, OrderType.MARKET, None, "MIS", self._tag(sig.strategy),
                               self.ex.market_protection_pct)
        else:
            price = marketable_limit(t_ltp, side, traded.tick_size, self.ex.entry_limit_buffer_ticks)
            req = OrderRequest(traded, side, qty, OrderType.LIMIT, price, "MIS", self._tag(sig.strategy))
        try:
            validate_order(req, self.cfg.risk.max_order_value, ref_price=t_ltp)
        except OrderValidationError as exc:
            raise SignalRejected(f"order validation: {exc}")
        if not self.limiter.try_acquire(mono):
            raise SignalRejected("order rate limit reached")

        pos = ManagedPosition(
            pid=f"T{next(self._ids):04d}", strategy=sig.strategy, underlying=underlying, traded=traded,
            side=side, direction=sig.direction, signal=sig, requested_qty=qty, signal_traded_price=t_ltp,
            tracker=tracker, tracker_ref=ref,
        )
        try:
            oid = self.broker.place_order(req)
        except BrokerError as exc:
            self.alerter.send(Alert(Level.WARNING, f"Entry order failed for {traded.tradingsymbol}", str(exc)))
            raise SignalRejected(f"broker error: {exc}")
        ack = self.clock.monotonic_ns()
        if sig.created_ns:
            self.latency.record("signal_to_order_ms", sig.created_ns, ack)
        if sig.trigger_ns:
            self.latency.record("trigger_to_signal_ms", sig.trigger_ns, sig.created_ns or ack)
        order = TrackedOrder(oid, "ENTRY", side, qty, req.price, ack, last_action_ns=ack)
        pos.entry = order
        self.positions[pos.pid] = pos
        self._by_order[oid] = (pos, order)
        self.risk.on_entry_sent(now)
        if traded.token != underlying.token:
            self.subscribe(traded)
        log.info("%s ENTRY %s %s x%d @ %s (%s)", pos.pid, side.value, traded.tradingsymbol, qty,
                 req.price or "MKT", sig.reason)
        return pos

    def _resolve(self, sig: Signal, underlying: Instrument, icfg: InstrumentConfig | None, u_ltp: float,
                 now: datetime) -> tuple[Instrument, Side, int]:
        units = sig.quantity or (icfg.quantity if icfg else 1)
        if isinstance(sig.execution, OptionExecution):
            if self.chain is None or icfg is None or not icfg.options_name:
                raise SignalRejected(f"options not configured for {underlying.tradingsymbol}")
            try:
                opt = self.chain.select(icfg.options_name, u_ltp, sig.direction, sig.execution, now.date(),
                                        icfg.strike_step)
            except NoContract as exc:
                raise SignalRejected(str(exc))
            self.store.instruments.setdefault(opt.token, opt)
            return opt, Side.BUY, units * opt.lot_size
        if isinstance(sig.execution, EquityExecution):
            if underlying.is_index:
                raise SignalRejected("index signals must use OptionExecution")
            side = Side.BUY if sig.direction is Direction.BULLISH else Side.SELL
            return underlying, side, units * underlying.lot_size
        raise SignalRejected(f"unsupported execution {sig.execution!r}")

    def _would_average(self, underlying: Instrument, traded: Instrument) -> bool:
        """Averaging is disabled: one live position per underlying and per traded
        instrument, regardless of strategy or direction."""
        return any(p.underlying.token == underlying.token or p.traded.token == traded.token
                   for p in self.active())

    @staticmethod
    def _tag(strategy: str) -> str:
        t = "".join(ch for ch in strategy if ch.isalnum())[:16]
        return f"AT{t}" if t else "AT"

    # ======================================================================
    # Order updates
    # ======================================================================
    def on_order_update(self, u: OrderUpdate) -> None:
        hit = self._by_order.get(u.order_id)
        if hit is None:
            return
        pos, order = hit
        if order.status.terminal and u.filled_qty <= order.filled:
            return  # stale/duplicate update
        delta = u.filled_qty - order.filled
        if delta < 0:
            log.warning("order %s filled qty went backwards (%d -> %d); ignoring", u.order_id, order.filled,
                        u.filled_qty)
            return
        if delta > 0:
            new_value = u.avg_price * u.filled_qty - order.avg * order.filled
            order.filled, order.avg = u.filled_qty, u.avg_price
            if order.purpose == "ENTRY":
                self._on_entry_fill(pos, delta, new_value, u)
            else:
                pos.exit_filled += delta
                pos.exit_value += new_value
        order.status = u.status
        order.message = u.status_message

        if order.purpose == "ENTRY" and order.status.terminal:
            if order.filled > 0:
                lat = self.latency.record("order_to_fill_ms", order.sent_ns, u.recv_mono_ns or self.clock.monotonic_ns())
                log.info("%s entry done: %d/%d @ %.2f (fill latency %.1f ms)", pos.pid, order.filled,
                         order.quantity, order.avg, lat)
            if u.status is OrderStatus.REJECTED:
                self.alerter.send(Alert(Level.WARNING, f"Entry rejected: {pos.traded.tradingsymbol}",
                                        u.status_message))
            if order.filled == 0:
                pos.state = PosState.CLOSED
                pos.closed_at = self.clock.now()
                self.risk.on_entry_abandoned()
                return
            if pos.state is PosState.ENTERING:
                pos.state = PosState.OPEN
        if order.purpose == "EXIT" and u.status is OrderStatus.REJECTED:
            self.alerter.send(Alert(Level.CRITICAL if pos.exit_attempts >= 2 else Level.WARNING,
                                    f"Exit rejected: {pos.traded.tradingsymbol}", u.status_message))
        self._maybe_close(pos)
        if pos.state is PosState.EXITING:
            self._drive_exit(pos)

    def _on_entry_fill(self, pos: ManagedPosition, delta: int, value: float, u: OrderUpdate) -> None:
        first = pos.entry_filled == 0
        pos.entry_filled += delta
        pos.entry_value += value
        if not first:
            return
        pos.opened_at = self.clock.now()
        self.risk.on_entry_filled(pos.opened_at)
        slip = (u.avg_price - pos.signal_traded_price) * pos.side.sign
        log.info("%s first fill @ %.2f, slippage %.2f/unit", pos.pid, u.avg_price, slip)
        if pos.tracker_ref is PriceRef.TRADED and pos.signal is not None:
            try:
                pos.tracker = StopTracker(pos.signal.stop, u.avg_price, pos.side.sign, pos.signal.target)
            except InvalidStop as exc:
                # Absolute stop already breached at our fill price: protect immediately.
                self.alerter.send(Alert(Level.WARNING, f"{pos.pid} stop breached at fill", str(exc)))
                pos.tracker = None
                self.begin_exit(pos, "STOP_AT_FILL")

    # ======================================================================
    # Ticks: stops, targets
    # ======================================================================
    def on_tick(self, tick: Tick) -> None:
        for p in self.active():
            if p.tracker is None or p.open_qty <= 0 or p.state is PosState.EXITING:
                continue
            if p.ref_token != tick.token:
                continue
            p.tracker.update(tick.ltp)
            hit = p.tracker.check(tick.ltp)
            if hit:
                self.begin_exit(p, hit)

    # ======================================================================
    # Exits
    # ======================================================================
    def begin_exit(self, pos: ManagedPosition, reason: str) -> None:
        if pos.state is PosState.CLOSED:
            return
        if pos.state is not PosState.EXITING:
            pos.exit_reason = reason
            pos.state = PosState.EXITING
            log.info("%s EXIT requested: %s", pos.pid, reason)
        if pos.entry_live:
            self._cancel(pos.entry)
        self._drive_exit(pos)

    def _drive_exit(self, pos: ManagedPosition) -> None:
        """Make sure a correctly-sized exit order is working. Idempotent."""
        if pos.state is not PosState.EXITING:
            return
        self._maybe_close(pos)
        if pos.state is PosState.CLOSED:
            return
        need = pos.open_qty
        live = pos.live_exit
        if need <= 0:
            return
        if live is not None:
            if live.quantity - live.filled == need:
                return
            # size mismatch (more entry fills arrived) -> replace
            self._cancel(live)
            if not live.status.terminal:
                return  # wait for cancel confirmation before re-placing
        self._place_exit(pos, need)

    def _place_exit(self, pos: ManagedPosition, qty: int) -> None:
        now_ns = self.clock.monotonic_ns()
        if not self.limiter.try_acquire(now_ns):
            log.warning("%s exit delayed by order rate limit", pos.pid)
            return
        side = pos.side.opposite
        inst = pos.traded
        ltp = self.store.ltp(inst.token)
        if ltp is None:
            try:
                ltp = self.broker.ltp([inst]).get(inst.token)
            except BrokerError:
                ltp = None
        pos.exit_attempts += 1
        aggression = self.ex.exit_limit_buffer_ticks * pos.exit_attempts
        last_resort = pos.exit_attempts > self.ex.exit_max_attempts
        if ltp is None or (last_resort and not inst.is_stock_option):
            req = OrderRequest(inst, side, qty, OrderType.MARKET, None, "MIS", self._tag(pos.strategy),
                               self.ex.market_protection_pct)
        else:
            req = OrderRequest(inst, side, qty, OrderType.LIMIT,
                               marketable_limit(ltp, side, inst.tick_size, aggression), "MIS",
                               self._tag(pos.strategy))
        try:
            validate_order(req, float("inf"))  # never block an exit on order-value caps
        except OrderValidationError as exc:
            self.alerter.send(Alert(Level.CRITICAL, f"Cannot build exit for {inst.tradingsymbol}", str(exc)))
            return
        try:
            oid = self.broker.place_order(req)
        except BrokerError as exc:
            self.alerter.send(Alert(Level.CRITICAL if pos.exit_attempts >= 2 else Level.WARNING,
                                    f"Exit order failed for {inst.tradingsymbol}", str(exc)))
            return
        o = TrackedOrder(oid, "EXIT", side, qty, req.price, now_ns, last_action_ns=now_ns)
        pos.exits.append(o)
        self._by_order[oid] = (pos, o)
        if pos.exit_attempts > self.ex.exit_max_attempts:
            self.alerter.send(Alert(Level.CRITICAL, f"Exit for {inst.tradingsymbol} still not filled",
                                    f"attempt {pos.exit_attempts}, qty {qty}. Check the position in Kite."))

    def _cancel(self, order: TrackedOrder) -> None:
        if order.status.terminal:
            return
        try:
            self.broker.cancel_order(order.order_id)
            order.last_action_ns = self.clock.monotonic_ns()
        except BrokerError as exc:
            log.warning("cancel %s failed: %s", order.order_id, exc)

    def _maybe_close(self, pos: ManagedPosition) -> None:
        if pos.state is PosState.CLOSED or pos.entry_live or pos.entry_filled == 0:
            return
        if pos.open_qty != 0 or pos.live_exit is not None:
            return
        pos.state = PosState.CLOSED
        pos.closed_at = self.clock.now()
        qty = pos.entry_filled
        gross = (pos.exit_avg - pos.entry_avg) * qty * pos.side.sign
        charges = round_trip_charges(pos.traded, pos.side, qty, pos.entry_avg, pos.exit_avg, self.cfg.charges).total
        net = gross - charges
        rec = TradeRecord(pos.pid, pos.strategy, pos.traded.key, pos.side, qty, pos.entry_avg, pos.exit_avg,
                          pos.opened_at or pos.closed_at, pos.closed_at, round(gross, 2), round(charges, 2),
                          round(net, 2), pos.exit_reason,
                          round((pos.entry_avg - pos.signal_traded_price) * pos.side.sign, 4) if not pos.adopted else 0.0)
        self.closed_trades.append(rec)
        self.risk.on_trade_closed(pos.closed_at, net, charges, rec)
        log.info("%s CLOSED %s net %.2f (gross %.2f, charges %.2f)", pos.pid, pos.exit_reason, net, gross, charges)
        self.on_closed(pos, net)

    # ======================================================================
    # Timer: timeouts, exit re-pricing, polling fallback
    # ======================================================================
    def on_timer(self) -> None:
        now_ns = self.clock.monotonic_ns()
        for p in self.active():
            e = p.entry
            if e and not e.status.terminal and now_ns - e.sent_ns > self.ex.entry_timeout_s * 1e9:
                if now_ns - e.last_action_ns > self.ex.entry_timeout_s * 1e9 or e.last_action_ns == e.sent_ns:
                    log.info("%s entry timed out with %d/%d filled; cancelling rest", p.pid, e.filled, e.quantity)
                    self._cancel(e)
            if p.state is PosState.EXITING:
                live = p.live_exit
                if live and now_ns - live.last_action_ns > self.ex.exit_retry_s * 1e9:
                    self._reprice_exit(p, live)
                elif live is None:
                    self._drive_exit(p)

    def _reprice_exit(self, pos: ManagedPosition, order: TrackedOrder) -> None:
        """Exit not filled in time: cancel it; the next drive places a more aggressive one."""
        order.last_action_ns = self.clock.monotonic_ns()
        self._cancel(order)

    def poll_orders(self) -> None:
        """Pull fallback for missed push updates."""
        ids = [oid for oid, (_, o) in self._by_order.items() if not o.status.terminal]
        if not ids:
            return
        try:
            for u in self.broker.order_status(ids):
                self.on_order_update(u)
        except BrokerError as exc:
            log.warning("order poll failed: %s", exc)

    # ======================================================================
    # Flatten / adopt (used by square-off and kill switch)
    # ======================================================================
    def cancel_pending_entries(self) -> None:
        for p in self.active():
            if p.entry_live:
                self._cancel(p.entry)

    def flatten_all(self, reason: str) -> None:
        for p in self.active():
            if p.entry_filled == 0 and p.entry_live:
                self._cancel(p.entry)
                continue
            self.begin_exit(p, reason)

    def adopt(self, bp: BrokerPosition, reason: str) -> ManagedPosition:
        """Take over a broker position we are not tracking (restart, manual trade,
        missed update) so the normal exit machinery can close it."""
        side = Side.BUY if bp.net_qty > 0 else Side.SELL
        inst = self.store.instruments.setdefault(bp.instrument.token, bp.instrument)
        pos = ManagedPosition(
            pid=f"A{next(self._ids):04d}", strategy="adopted", underlying=inst, traded=inst, side=side,
            direction=Direction.BULLISH if side is Side.BUY else Direction.BEARISH, signal=None,
            requested_qty=abs(bp.net_qty), signal_traded_price=bp.avg_price, state=PosState.OPEN,
            entry_filled=abs(bp.net_qty), entry_value=abs(bp.net_qty) * bp.avg_price, adopted=True,
            opened_at=self.clock.now(),
        )
        self.positions[pos.pid] = pos
        self.subscribe(inst)
        self.alerter.send(Alert(Level.WARNING, f"Adopted untracked position {inst.tradingsymbol}",
                                f"net {bp.net_qty} @ {bp.avg_price:.2f}: {reason}"))
        return pos

    def tracked_net(self) -> dict[int, int]:
        net: dict[int, int] = {}
        for p in self.positions.values():
            if p.open_qty:
                net[p.traded.token] = net.get(p.traded.token, 0) + p.open_qty * p.side.sign
        return net
