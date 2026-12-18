"""Execution engine: turns Signals into orders, tracks real fills, keeps a
broker-side protective stop on every position, manages exits and books P&L net
of charges.

Design notes
- Single-threaded: called from the app's event loop only, so no locks.
- The hot path (signal -> order) does no disk I/O; journaling is queued to a
  background writer by the risk store.
- Fills are taken from broker order updates (cumulative filled qty / average
  price), never assumed. Partial fills become positions of the filled size.
- Protective stop: once an entry fills, an SL (stop-limit) order for the open
  quantity rests at the broker, so the stop survives an app crash or a lost
  connection. It must be acknowledged within ``protective_verify_s`` or the
  position is exited and CRITICAL alerts go out.
- There is never more than one exit-side order per position. Any exit (target,
  strategy, square-off, kill switch) MODIFIES the resting SL into a marketable
  limit instead of placing a second order, so a stop and an exit can never
  both fill and flip the position.
- No blind retries: a new exit order is only placed after the previous one is
  confirmed terminal by the broker.
- Overnight positions (CNC, bought shares only) keep all of this, plus: they are
  saved on every change and restored by the next start, their stop order is
  placed again each morning (orders are valid for one day), and nothing is sent
  or judged on prices while the exchange is closed. An exit decided after the
  close goes out at the next open.
"""

from __future__ import annotations

import enum
import itertools
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable

from .. import codec
from ..alerts import Alert, Alerter, Level
from ..clock import Clock
from ..config import AppConfig, InstrumentConfig
from ..latency import LatencyStats
from ..market_sessions import NO_GATE, EntryGate
from ..marketdata.store import MarketDataStore
from ..models import (CNC, MIS, BrokerOrder, BrokerPosition, Direction, Instrument, OrderRequest, OrderStatus, OrderType,
                      OrderUpdate, Side, Tick, TradeRecord)
from ..risk.manager import RiskManager
from ..strategy.base import PositionView, Signal
from ..strategy.options import EquityExecution, NoContract, OptionChain, OptionExecution
from ..strategy.stops import InvalidStop, PriceRef, StopTracker
from .broker import Broker, BrokerError
from .charges import round_trip_charges
from .validation import (OrderRateLimiter, OrderValidationError, marketable_limit, round_to_tick,
                         validate_order)

log = logging.getLogger("algotrade.execution")


@codec.saved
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
    order_type: OrderType = OrderType.LIMIT
    trigger: float | None = None
    protective: bool = False  # resting SL order
    converted: bool = False  # protective SL turned into a limit exit
    acked: bool = False  # broker has reported on this order at least once
    cancel_requested: bool = False


@codec.saved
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
    stop_hit_ns: int = 0
    exit_requested_ltp: float | None = None  # traded LTP when the exit decision was made
    stop_history: list[tuple[str, float, float, str]] = field(default_factory=list)
    latency: dict = field(default_factory=dict)
    product: str = MIS
    # Overnight only. ``day_base`` is the open P&L earlier days already counted, so
    # the daily loss limit sees today's change. ``mark`` is the last price seen.
    day: str = ""
    day_base: float = 0.0
    mark: float | None = None
    high: float | None = None  # best and worst traded price while open, for the journal
    low: float | None = None

    def saw(self, price: float) -> None:
        self.high = price if self.high is None else max(self.high, price)
        self.low = price if self.low is None else min(self.low, price)

    @property
    def overnight(self) -> bool:
        return self.product != MIS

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
        on_closed: Callable[[ManagedPosition, TradeRecord], None] | None = None,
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
        self.on_closed = on_closed or (lambda pos, rec: None)
        self.latency = LatencyStats()
        self.limiter = OrderRateLimiter(self.ex.max_orders_per_second, self.ex.max_orders_per_minute,
                                        self.ex.max_orders_per_day)
        self.positions: dict[str, ManagedPosition] = {}
        self._by_order: dict[str, tuple[ManagedPosition, TrackedOrder]] = {}
        self._seen_signals: set[str] = set()
        self._ids = itertools.count(1)
        self.rejections: list[tuple[str, str]] = []  # (signal key, reason)
        self.on_rejected: Callable[[Signal, str], None] = lambda sig, reason: None
        self.gates: dict[str, EntryGate] = {}  # strategy -> the market sessions it may enter in
        self.closed_trades: list[TradeRecord] = []
        self._next_mark_save = 0

    # ======================================================================
    # Queries
    # ======================================================================
    def active(self) -> list[ManagedPosition]:
        return [p for p in self.positions.values() if p.state is not PosState.CLOSED]

    def has_live_orders(self, product: str | None = None) -> bool:
        return any(not o.status.terminal for p, o in self._by_order.values() if product in (None, p.product))

    def market_open(self) -> bool:
        return self.cfg.session.is_open(self.clock.now())

    def _waiting_for_open(self, p: ManagedPosition) -> bool:
        """Until the first price of today's session arrives, all we know is yesterday's
        close or the pre-open auction price, and neither can be traded."""
        if not p.overnight:
            return False
        return not (self.market_open() and self._traded_today(self.store.ticks.get(p.traded.token)))

    def _traded_today(self, tick: Tick | None) -> bool:
        return (tick is not None and tick.exchange_ts.date() == self.clock.now().date()
                and self.cfg.session.is_open(tick.exchange_ts))

    def uncertain_orders(self) -> list[str]:
        """Orders the broker has not acknowledged within ack_timeout_s."""
        now = self.clock.monotonic_ns()
        lim = self.ex.ack_timeout_s * 1e9
        return [o.order_id for _, o in self._by_order.values()
                if not o.acked and not o.status.terminal and now - o.sent_ns > lim]

    def unrealized(self) -> float:
        """Today's mark-to-market of open quantity at LTP, minus estimated round-trip
        charges. A position held overnight counts from the last price of its previous day."""
        total = 0.0
        for p in self.active():
            ltp = self.store.ltp(p.traded.token)
            if ltp is None or self._waiting_for_open(p):
                ltp = p.mark  # never judge it on a pre-open auction price
            if p.open_qty > 0 and ltp is not None:
                total += self._open_pnl(p, ltp) - p.day_base
        return total

    def position_rows(self) -> list[dict]:
        """Open positions of every strategy, for display. ``pnl`` counts from the entry, after
        estimated round-trip charges. ``stop_on`` is set when stop and target are prices of
        another instrument, such as the index behind an option."""
        out = []
        for p in self.active():
            price = self.store.ltp(p.traded.token)
            if price is None or self._waiting_for_open(p):
                price = p.mark
            filled = p.open_qty > 0
            ref = p.underlying if p.tracker_ref is PriceRef.UNDERLYING else p.traded
            out.append({
                "id": p.pid, "strategy": p.strategy, "symbol": p.traded.tradingsymbol, "side": p.side.value,
                "qty": p.open_qty, "state": p.state.value, "overnight": p.overnight,
                "entry_price": round(p.entry_avg, 2) if p.entry_filled else None, "ltp": price,
                "pnl": round(self._open_pnl(p, price), 2) if filled and price is not None else None,
                "stop": p.tracker.stop if p.tracker else None, "target": p.tracker.target if p.tracker else None,
                "stop_on": ref.tradingsymbol if ref.token != p.traded.token else None,
                "opened_at": p.opened_at.isoformat(timespec="seconds") if p.opened_at else None})
        return out

    def _open_pnl(self, p: ManagedPosition, price: float) -> float:
        q = p.open_qty
        chg = round_trip_charges(p.traded, p.side, q, p.entry_avg, price, self.cfg.charges,
                                 delivery=self._delivery(p)).total
        return (price - p.entry_avg) * q * p.side.sign - chg

    def _delivery(self, p: ManagedPosition) -> bool:
        """Zerodha charges CNC shares sold the day they were bought like intraday ones."""
        return p.overnight and p.opened_at is not None and p.opened_at.date() != self.clock.now().date()

    def open_risk_and_exposure(self) -> tuple[float, float]:
        risk = exposure = 0.0
        for p in self.active():
            qty = p.open_qty if p.entry_filled else p.requested_qty
            px = p.entry_avg if p.entry_filled else p.signal_traded_price
            exposure += qty * px
            if p.tracker is not None and (p.tracker_ref is PriceRef.TRADED or p.traded.token == p.underlying.token):
                risk += max(0.0, (px - p.tracker.stop) * p.side.sign) * qty
        return risk, exposure

    # ExecutionPort for strategies --------------------------------------
    def views(self, strategy: str | None = None) -> list[PositionView]:
        out = []
        for p in self.active():
            if strategy is None or p.strategy == strategy:
                out.append(PositionView(p.strategy, p.underlying.token, p.traded, p.direction, p.open_qty,
                                        p.entry_avg, p.tracker.stop if p.tracker else 0.0,
                                        p.tracker.target if p.tracker else None, p.state.value, p.pid,
                                        p.entry_filled, p.opened_at, p.product))
        return out

    def tighten_stop(self, strategy: str, underlying_token: int, level: float, reason: str = "STRATEGY") -> bool:
        for p in self.active():
            if p.strategy == strategy and p.underlying.token == underlying_token and p.tracker:
                old = p.tracker.stop
                if p.tracker.tighten(level):
                    self._stop_moved(p, old, reason)
                    return True
                return False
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
        pos, _ = self.submit(sig)
        return pos

    def submit(self, sig: Signal) -> tuple[ManagedPosition | None, str]:
        try:
            return self._enter(sig), ""
        except SignalRejected as exc:
            self.rejections.append((sig.key, str(exc)))
            log.info("signal %s rejected: %s", sig.key, exc)
            self.on_rejected(sig, str(exc))
            return None, str(exc)

    def _enter(self, sig: Signal) -> ManagedPosition:
        if sig.key in self._seen_signals:
            raise SignalRejected("duplicate signal")
        self._seen_signals.add(sig.key)
        now = self.clock.now()
        mono = self.clock.monotonic_ns()
        closed = self._gate(sig.strategy).blocked(now)
        if closed:
            raise SignalRejected(closed)

        underlying = self.store.instruments.get(sig.token)
        if underlying is None:
            raise SignalRejected(f"unknown instrument {sig.token}")
        icfg = self.instrument_cfg.get(sig.token)
        u_ltp = self.store.ltp(sig.token)
        if u_ltp is None:
            raise SignalRejected("no price for signal instrument")
        if self.uncertain_orders():
            raise SignalRejected("uncertain broker order state")

        traded, side, qty = self._resolve(sig, underlying, icfg, u_ltp, now)
        if sig.product != MIS and not (sig.product == CNC and traded.token == underlying.token and side is Side.BUY):
            raise SignalRejected(f"only bought shares can be held overnight, not {side.value} {sig.product} "
                                 f"{traded.tradingsymbol}")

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
        try:
            if ref is PriceRef.UNDERLYING:
                tracker = StopTracker(sig.stop, u_ltp, sig.direction.sign, sig.target)
                per_unit_risk = tracker.initial_risk if traded.token == underlying.token else 0.0
            else:  # validated now; rebuilt from the actual fill price later
                per_unit_risk = StopTracker(sig.stop, t_ltp, side.sign, sig.target).initial_risk
        except InvalidStop as exc:
            raise SignalRejected(str(exc))

        # ---- risk gate (includes no-averaging and data-health checks) ----
        open_risk, open_exposure = self.open_risk_and_exposure()
        reason = self.risk.check_entry(
            now=now,
            open_positions=len(self.active()),
            pending_entries=self.risk.pending_entries,
            averaging=self._would_average(underlying, traded),
            unrealized=self.unrealized(),
            open_risk=open_risk,
            new_risk=per_unit_risk * qty,
            open_exposure=open_exposure,
            new_exposure=t_ltp * qty,
        )
        if reason:
            raise SignalRejected(reason)
        ok, why = self.store.health.entries_allowed([underlying.token], mono)
        if not ok:
            raise SignalRejected(why)

        # ---- build + validate the order ----
        if sig.max_price is not None and (t_ltp - sig.max_price) * side.sign > 1e-9:
            raise SignalRejected(f"price {t_ltp} already beyond max entry price {sig.max_price}")
        if sig.min_price is not None and (sig.min_price - t_ltp) * side.sign > 1e-9:
            raise SignalRejected(f"price {t_ltp} short of min entry price {sig.min_price}")
        tag = self._tag(sig.strategy)
        if sig.limit_price is not None:
            req = OrderRequest(traded, side, qty, OrderType.LIMIT,
                               round_to_tick(sig.limit_price, traded.tick_size, side.opposite), sig.product, tag)
        elif self.ex.entry_order_type == "MARKET" and not traded.is_stock_option and sig.max_price is None:
            req = OrderRequest(traded, side, qty, OrderType.MARKET, None, sig.product, tag,
                               self.ex.market_protection_pct)
        else:
            price = marketable_limit(t_ltp, side, traded.tick_size, self.ex.entry_limit_buffer_ticks)
            if sig.max_price is not None:
                cap = round_to_tick(sig.max_price, traded.tick_size, side.opposite)
                price = min(price, cap) if side is Side.BUY else max(price, cap)
            req = OrderRequest(traded, side, qty, OrderType.LIMIT, price, sig.product, tag)
        try:
            validate_order(req, self.cfg.risk.max_order_value, ref_price=t_ltp)
        except OrderValidationError as exc:
            raise SignalRejected(f"order validation: {exc}")
        if not self.limiter.try_acquire(mono):
            raise SignalRejected("order rate limit reached")

        pos = ManagedPosition(
            pid=f"T{next(self._ids):04d}", strategy=sig.strategy, underlying=underlying, traded=traded,
            side=side, direction=sig.direction, signal=sig, requested_qty=qty, signal_traded_price=t_ltp,
            tracker=tracker, tracker_ref=ref, product=sig.product, day=now.date().isoformat(),
        )
        try:
            oid = self.broker.place_order(req)
        except BrokerError as exc:
            self.alerter.send(Alert(Level.WARNING, f"Entry order failed for {traded.tradingsymbol}", str(exc)))
            raise SignalRejected(f"broker error: {exc}")
        ack = self.clock.monotonic_ns()
        if sig.created_ns:
            pos.latency["signal_to_order_ms"] = self.latency.record("signal_to_order_ms", sig.created_ns, ack)
        if sig.trigger_ns:
            pos.latency["trigger_to_signal_ms"] = self.latency.record(
                "trigger_to_signal_ms", sig.trigger_ns, sig.created_ns or ack)
        order = TrackedOrder(oid, "ENTRY", side, qty, req.price, ack, last_action_ns=ack, order_type=req.order_type)
        pos.entry = order
        self.positions[pos.pid] = pos
        self._by_order[oid] = (pos, order)
        self.risk.on_entry_sent(now)
        if traded.token != underlying.token:
            self.subscribe(traded)
        log.info("%s ENTRY %s %s x%d @ %s (%s)", pos.pid, side.value, traded.tradingsymbol, qty,
                 req.price or "MKT", sig.reason)
        return pos

    def _gate(self, strategy: str) -> EntryGate:
        return self.gates.get(strategy, NO_GATE)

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
        order.acked = True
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
                if pos.state is not PosState.EXITING:  # protective stop filled at the broker
                    pos.state = PosState.EXITING
                    pos.exit_reason = pos.exit_reason or "STOP"
            self._save(pos)
        prev = order.status
        order.status = u.status
        order.message = u.status_message

        if order.purpose == "ENTRY" and order.status.terminal:
            if order.filled > 0:
                lat = self.latency.record("order_to_fill_ms", order.sent_ns,
                                          u.recv_mono_ns or self.clock.monotonic_ns())
                pos.latency["order_to_fill_ms"] = lat
                log.info("%s entry done: %d/%d @ %.2f (fill latency %.1f ms)", pos.pid, order.filled,
                         order.quantity, order.avg, lat)
            if u.status is OrderStatus.REJECTED:
                self.alerter.send(Alert(Level.WARNING, f"Entry rejected: {pos.traded.tradingsymbol}",
                                        u.status_message))
            if order.filled == 0:
                pos.state = PosState.CLOSED
                pos.closed_at = self.clock.now()
                self.risk.on_entry_abandoned()
                self.on_closed(pos, None)
                return
            if pos.state is PosState.ENTERING:
                pos.state = PosState.OPEN
        if order.purpose == "EXIT" and order.status.terminal and order.filled < order.quantity \
                and pos.open_qty > 0 and prev is not order.status:
            self._exit_order_died(pos, order, u)
        self._maybe_close(pos)
        if pos.state is PosState.EXITING:
            self._drive_exit(pos)
        elif pos.state in (PosState.ENTERING, PosState.OPEN):
            self._ensure_protection(pos)

    def _exit_order_died(self, pos: ManagedPosition, order: TrackedOrder, u: OrderUpdate) -> None:
        if u.status is OrderStatus.REJECTED:
            if order.protective and not order.converted:
                self._protection_failed(pos, f"protective stop rejected: {u.status_message}")
            else:
                self.alerter.send(Alert(Level.CRITICAL if pos.exit_attempts >= 2 else Level.WARNING,
                                        f"Exit rejected: {pos.traded.tradingsymbol}", u.status_message))
        elif u.status is OrderStatus.CANCELLED and self._waiting_for_open(pos):
            log.info("%s order %s expired at the close; placed again at the next open", pos.pid, order.order_id)
        elif u.status is OrderStatus.CANCELLED and not order.cancel_requested:
            self.alerter.send(Alert(Level.WARNING, f"{'Protective stop' if order.protective else 'Exit'} for "
                                    f"{pos.traded.tradingsymbol} cancelled outside the app",
                                    "A replacement is being placed."))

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
                # The stop is already breached at our fill price: protect immediately.
                self.alerter.send(Alert(Level.WARNING, f"{pos.pid} invalid risk at fill", str(exc)))
                pos.tracker = None
                self.begin_exit(pos, "INVALID_RISK_AT_FILL")

    # ======================================================================
    # Protective stop at the broker
    # ======================================================================
    def _stop_trigger(self, pos: ManagedPosition) -> float:
        side = pos.side.opposite
        # Round towards the position: a stop is never widened by rounding.
        return round_to_tick(pos.tracker.stop, pos.traded.tick_size, side.opposite)

    def _ensure_protection(self, pos: ManagedPosition) -> None:
        if not self.ex.protective_stop or pos.tracker is None or pos.open_qty <= 0:
            return
        if pos.tracker_ref is not PriceRef.TRADED and pos.traded.token != pos.underlying.token:
            return  # stop measured on another instrument: cannot be expressed as a broker SL
        if self._waiting_for_open(pos):
            return
        live = pos.live_exit
        if live is not None:
            if live.protective and not live.converted and live.quantity - live.filled != pos.open_qty \
                    and not live.cancel_requested:
                self._modify(pos, live, quantity=live.filled + pos.open_qty)
            return
        side = pos.side.opposite
        trigger = self._stop_trigger(pos)
        tick = pos.traded.tick_size
        price = self._sl_limit(trigger, side, tick)
        req = OrderRequest(pos.traded, side, pos.open_qty, OrderType.SL, price, pos.product, self._tag(pos.strategy),
                           trigger_price=trigger)
        if not self.limiter.try_acquire(self.clock.monotonic_ns()):
            log.warning("%s protective stop delayed by order rate limit", pos.pid)
            return
        try:
            oid = self.broker.place_order(req)
        except BrokerError as exc:
            self._protection_failed(pos, f"protective stop placement failed: {exc}")
            return
        now = self.clock.monotonic_ns()
        o = TrackedOrder(oid, "EXIT", side, pos.open_qty, price, now, last_action_ns=now,
                         order_type=OrderType.SL, trigger=trigger, protective=True)
        pos.exits.append(o)
        self._by_order[oid] = (pos, o)
        log.info("%s protective SL %s x%d trigger %.2f limit %.2f", pos.pid, side.value, pos.open_qty, trigger, price)

    def _sl_limit(self, trigger: float, side: Side, tick: float) -> float:
        """Limit price of the SL order: ``protective_sl_limit_ticks`` beyond the trigger
        in the exit direction, so a triggered stop is marketable in a fast move."""
        offset = self.ex.protective_sl_limit_ticks * tick
        price = trigger - offset if side is Side.SELL else trigger + offset
        return round_to_tick(max(tick, price), tick)

    def _protection_failed(self, pos: ManagedPosition, why: str) -> None:
        self.alerter.send(Alert(Level.CRITICAL, f"Protective stop FAILED for {pos.traded.tradingsymbol}",
                                f"{why}. Exiting the position now."))
        self.begin_exit(pos, "PROTECTIVE_STOP_FAILED")

    def _sync_protective(self, pos: ManagedPosition) -> None:
        live = pos.live_exit
        if not live or not live.protective or live.converted or pos.tracker is None:
            return
        trigger = self._stop_trigger(pos)
        if live.trigger is not None and abs(trigger - live.trigger) < pos.traded.tick_size / 2:
            return
        price = self._sl_limit(trigger, live.side, pos.traded.tick_size)
        if self._modify(pos, live, price=price, trigger_price=trigger):
            live.trigger, live.price = trigger, price

    def _stop_moved(self, pos: ManagedPosition, old: float, reason: str) -> None:
        pos.stop_history.append((self.clock.now().isoformat(timespec="seconds"), old, pos.tracker.stop, reason))
        self._save(pos)
        self._sync_protective(pos)

    # ======================================================================
    # Ticks: stops, targets
    # ======================================================================
    def on_tick(self, tick: Tick) -> None:
        for p in self.active():
            if p.traded.token == tick.token and p.open_qty > 0 and not self._waiting_for_open(p):
                p.saw(tick.ltp)
            if p.tracker is None or p.open_qty <= 0 or p.state is PosState.EXITING:
                continue
            if p.ref_token != tick.token:
                continue
            if p.overnight and not (self.market_open() and self._traded_today(tick)):
                continue  # pre-open auction prices and yesterday's close are not tradable
            old = p.tracker.stop
            p.tracker.update(tick.ltp)
            if p.tracker.stop != old:
                self._stop_moved(p, old, "TRAIL")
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
            pos.exit_requested_ltp = self.store.ltp(pos.traded.token)
            if reason == "STOP":
                pos.stop_hit_ns = self.clock.monotonic_ns()
            log.info("%s EXIT requested: %s", pos.pid, reason)
            self._save(pos)
        elif reason.startswith("SQUAREOFF") or reason.startswith("STRATEGY"):
            pos.stop_hit_ns = 0  # an urgent exit overrides waiting for a triggered stop
        if pos.entry_live:
            self._cancel(pos.entry)
        self._drive_exit(pos)

    def _drive_exit(self, pos: ManagedPosition) -> None:
        """Make sure exactly one correctly-sized exit order is working. Idempotent."""
        if pos.state is not PosState.EXITING:
            return
        self._maybe_close(pos)
        if pos.state is PosState.CLOSED:
            return
        need = pos.open_qty
        live = pos.live_exit
        if need <= 0 or self._waiting_for_open(pos):
            return
        if live is not None:
            if live.cancel_requested:
                return  # wait for the broker to confirm the cancel
            if live.quantity - live.filled != need:
                self._modify(pos, live, quantity=live.filled + need)
            if live.protective and not live.converted:
                waiting_for_stop = pos.stop_hit_ns and (
                    self.clock.monotonic_ns() - pos.stop_hit_ns < self.ex.stop_trigger_grace_s * 1e9)
                if not waiting_for_stop:
                    self._convert_to_limit(pos, live)
            return
        self._place_exit(pos, need)

    def _exit_price(self, pos: ManagedPosition, side: Side) -> float | None:
        ltp = self.store.ltp(pos.traded.token)
        if ltp is None:
            try:
                ltp = self.broker.ltp([pos.traded]).get(pos.traded.token)
            except BrokerError:
                return None
        if ltp is None:
            return None
        tick = pos.traded.tick_size
        if pos.exit_attempts > self.ex.exit_max_attempts:
            # Last resort: far through the market (bounded by market_protection_pct).
            far = ltp * (1 + side.sign * self.ex.market_protection_pct / 100)
            return round_to_tick(max(tick, far), tick, side)
        return marketable_limit(ltp, side, tick, self.ex.exit_limit_buffer_ticks * max(1, pos.exit_attempts))

    def _convert_to_limit(self, pos: ManagedPosition, live: TrackedOrder) -> None:
        pos.exit_attempts += 1
        price = self._exit_price(pos, live.side)
        if price is None:
            self.alerter.send(Alert(Level.CRITICAL, f"No price to exit {pos.traded.tradingsymbol}",
                                    "Protective stop left in place."))
            return
        if self._modify(pos, live, price=price, order_type=OrderType.LIMIT):
            live.converted = True
            live.order_type = OrderType.LIMIT
            live.price = price
            log.info("%s protective SL converted to LIMIT exit @ %.2f", pos.pid, price)

    def _modify(self, pos: ManagedPosition, order: TrackedOrder, **kw) -> bool:
        try:
            self.broker.modify_order(order.order_id, **kw)
            order.last_action_ns = self.clock.monotonic_ns()
            if kw.get("quantity"):
                order.quantity = kw["quantity"]
            return True
        except BrokerError as exc:
            log.warning("%s modify %s failed: %s", pos.pid, order.order_id, exc)
            order.last_action_ns = self.clock.monotonic_ns()
            return False

    def _place_exit(self, pos: ManagedPosition, qty: int) -> None:
        now_ns = self.clock.monotonic_ns()
        if not self.limiter.try_acquire(now_ns):
            log.warning("%s exit delayed by order rate limit", pos.pid)
            return
        side = pos.side.opposite
        inst = pos.traded
        pos.exit_attempts += 1
        price = self._exit_price(pos, side)
        if price is None:
            req = OrderRequest(inst, side, qty, OrderType.MARKET, None, pos.product, self._tag(pos.strategy),
                               self.ex.market_protection_pct)
        else:
            req = OrderRequest(inst, side, qty, OrderType.LIMIT, price, pos.product, self._tag(pos.strategy))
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
        o = TrackedOrder(oid, "EXIT", side, qty, req.price, now_ns, last_action_ns=now_ns, order_type=req.order_type)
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
            order.cancel_requested = True
            order.last_action_ns = self.clock.monotonic_ns()
        except BrokerError as exc:
            log.warning("cancel %s failed: %s", order.order_id, exc)

    def _maybe_close(self, pos: ManagedPosition) -> None:
        if pos.state is PosState.CLOSED or pos.entry_live or pos.entry_filled == 0:
            return
        if pos.open_qty != 0:
            return
        live = pos.live_exit
        if live is not None:
            if live.filled < live.quantity and not live.cancel_requested:
                self._cancel(live)  # e.g. a protective stop left over after a partial exit
            if not live.status.terminal and live.filled < live.quantity:
                pass  # closing anyway: position is flat; the cancel confirmation will follow
        pos.state = PosState.CLOSED
        pos.closed_at = self.clock.now()
        qty = pos.entry_filled
        gross = (pos.exit_avg - pos.entry_avg) * qty * pos.side.sign
        charges = round_trip_charges(pos.traded, pos.side, qty, pos.entry_avg, pos.exit_avg, self.cfg.charges,
                                     delivery=self._delivery(pos)).total
        net = gross - charges
        exit_slip = None
        if pos.exit_requested_ltp is not None:
            exit_slip = round((pos.exit_requested_ltp - pos.exit_avg) * pos.side.sign, 4)
        rec = TradeRecord(pos.pid, pos.strategy, pos.traded.key, pos.side, qty, pos.entry_avg, pos.exit_avg,
                          pos.opened_at or pos.closed_at, pos.closed_at, round(gross, 2), round(charges, 2),
                          round(net, 2), pos.exit_reason,
                          round((pos.entry_avg - pos.signal_traded_price) * pos.side.sign, 4) if not pos.adopted else 0.0,
                          meta={"latency": dict(pos.latency), "exit_slippage": exit_slip,
                                "stop_history": list(pos.stop_history),
                                "initial_stop": pos.stop_history[0][1] if pos.stop_history else (
                                    pos.tracker.stop if pos.tracker else None),
                                "final_stop": pos.tracker.stop if pos.tracker else None,
                                "token": pos.traded.token})
        self.closed_trades.append(rec)
        self.forget_saved(pos)
        self.risk.on_trade_closed(pos.closed_at, net - pos.day_base, charges, rec)
        log.info("%s CLOSED %s net %.2f (gross %.2f, charges %.2f)", pos.pid, pos.exit_reason, net, gross, charges)
        self.on_closed(pos, rec)

    # ======================================================================
    # Timer: timeouts, protective-stop verification, exit re-pricing
    # ======================================================================
    def on_timer(self) -> None:
        now_ns = self.clock.monotonic_ns()
        self._roll_overnight(now_ns)
        for p in self.active():
            if self._waiting_for_open(p):
                continue
            e = p.entry
            timeout = (p.signal.entry_timeout_s if p.signal and p.signal.entry_timeout_s else self.ex.entry_timeout_s)
            if e and not e.status.terminal and now_ns - e.sent_ns > timeout * 1e9:
                if not e.cancel_requested or now_ns - e.last_action_ns > timeout * 1e9:
                    log.info("%s entry timed out with %d/%d filled; cancelling rest", p.pid, e.filled, e.quantity)
                    self._cancel(e)
            elif e and not e.status.terminal and not e.cancel_requested:
                ended = self._gate(p.strategy).expired(self.clock.now())
                if ended:  # shares already bought are kept and managed as usual
                    log.info("%s entry order cancelled with %d/%d filled: %s", p.pid, e.filled, e.quantity, ended)
                    self._cancel(e)
                    if e.cancel_requested and p.signal is not None:
                        self.on_rejected(p.signal, f"{ended}, order cancelled with {e.filled} filled")
            live = p.live_exit
            if live and live.protective and not live.acked and now_ns - live.sent_ns > self.ex.protective_verify_s * 1e9:
                self._verify_protective(p, live)
            if p.state is PosState.EXITING:
                live = p.live_exit
                if live is None:
                    self._drive_exit(p)
                elif live.protective and not live.converted:
                    self._drive_exit(p)  # converts once the stop-trigger grace has passed
                elif now_ns - live.last_action_ns > self.ex.exit_retry_s * 1e9:
                    self._reprice_exit(p, live)
            elif p.state in (PosState.OPEN, PosState.ENTERING) and p.live_exit is None:
                self._ensure_protection(p)

    def _verify_protective(self, pos: ManagedPosition, live: TrackedOrder) -> None:
        try:
            for u in self.broker.order_status([live.order_id]):
                self.on_order_update(u)
        except BrokerError as exc:
            log.warning("protective stop status unavailable: %s", exc)
        if live.acked:
            return
        if not getattr(live, "_alerted", False):
            live._alerted = True  # type: ignore[attr-defined]
            self.risk.block("uncertain order state")
            self._protection_failed(pos, f"protective stop {live.order_id} not acknowledged by the broker")

    def _reprice_exit(self, pos: ManagedPosition, order: TrackedOrder) -> None:
        """Exit not filled in time: modify it to a more aggressive price. If the
        modify is refused, cancel it; a new exit is placed only after the broker
        confirms the cancel."""
        if order.cancel_requested:
            return
        pos.exit_attempts += 1
        price = self._exit_price(pos, order.side)
        if price is not None and self._modify(pos, order, price=price, order_type=OrderType.LIMIT
                                              if order.order_type is not OrderType.LIMIT else None):
            order.price = price
            order.order_type = OrderType.LIMIT
            order.converted = order.converted or order.protective
        else:
            self._cancel(order)
        if pos.exit_attempts > self.ex.exit_max_attempts:
            self.alerter.send(Alert(Level.CRITICAL, f"Exit for {pos.traded.tradingsymbol} still not filled",
                                    f"attempt {pos.exit_attempts}, qty {pos.open_qty}. Check the position in Kite."))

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
    # Flatten / adopt (used by square-off, kill switch, restart recovery)
    # ======================================================================
    def cancel_pending_entries(self) -> None:
        for p in self.active():
            if p.entry_live:
                self._cancel(p.entry)

    def flatten_all(self, reason: str, overnight_too: bool = False) -> None:
        for p in self.active():
            if p.overnight and not overnight_too:
                continue
            if p.entry_filled == 0 and p.entry_live:
                self._cancel(p.entry)
                continue
            self.begin_exit(p, reason)

    def adopt(self, bp: BrokerPosition, reason: str, resting: BrokerOrder | None = None) -> ManagedPosition:
        """Take over a broker position we are not tracking (restart, manual trade,
        missed update) so the normal exit machinery can close it. ``resting`` is an
        existing exit-side order (e.g. our protective SL from before a restart):
        it is reused, so no second exit order is placed."""
        side = Side.BUY if bp.net_qty > 0 else Side.SELL
        inst = self.store.instruments.setdefault(bp.instrument.token, bp.instrument)
        pos = ManagedPosition(
            pid=f"A{next(self._ids):04d}", strategy="adopted", underlying=inst, traded=inst, side=side,
            direction=Direction.BULLISH if side is Side.BUY else Direction.BEARISH, signal=None,
            requested_qty=abs(bp.net_qty), signal_traded_price=bp.avg_price, state=PosState.OPEN,
            entry_filled=abs(bp.net_qty), entry_value=abs(bp.net_qty) * bp.avg_price, adopted=True,
            opened_at=self.clock.now(),
        )
        if resting is not None:
            now = self.clock.monotonic_ns()
            o = TrackedOrder(resting.order_id, "EXIT", resting.side, resting.quantity, resting.price, now,
                             last_action_ns=now, order_type=resting.order_type, trigger=resting.trigger_price,
                             protective=resting.order_type is OrderType.SL, acked=True, filled=resting.filled_qty)
            pos.exits.append(o)
            self._by_order[o.order_id] = (pos, o)
        self.positions[pos.pid] = pos
        self.subscribe(inst)
        self.alerter.send(Alert(Level.WARNING, f"Adopted untracked position {inst.tradingsymbol}",
                                f"net {bp.net_qty} @ {bp.avg_price:.2f}: {reason}"))
        return pos

    # ======================================================================
    # Positions held overnight
    # ======================================================================
    def _save(self, pos: ManagedPosition) -> None:
        """Queued to the risk store's writer thread, so no disk I/O here."""
        if not pos.overnight or pos.open_qty <= 0:
            return
        sig = replace(pos.signal, meta={}) if pos.signal else None
        state = codec.dumps(replace(pos, entry=None, exits=[], signal=sig))
        self.risk.store.save_position(self.cfg.mode, pos.pid, state)

    def forget_saved(self, pos: ManagedPosition) -> None:
        if pos.overnight:
            self.risk.store.delete_position(self.cfg.mode, pos.pid)

    def _roll_overnight(self, now_ns: int) -> None:
        """Remember the last price, and on a new day restart the day's P&L from it."""
        today = self.clock.now().date().isoformat()
        save_marks = now_ns >= self._next_mark_save
        for p in self.active():
            if not p.overnight or p.open_qty <= 0:
                continue
            if p.day != today:
                self._new_day(p, today)
            ltp = self.store.ltp(p.traded.token)
            if ltp is not None and not self._waiting_for_open(p):
                p.mark = ltp
            if save_marks:
                self._save(p)
        if save_marks:
            self._next_mark_save = now_ns + 60_000_000_000

    def _new_day(self, p: ManagedPosition, today: str) -> None:
        p.day = today
        p.day_base = self._open_pnl(p, p.mark if p.mark is not None else p.entry_avg)
        p.exit_attempts = 0
        self._save(p)

    def load_saved(self) -> list[ManagedPosition]:
        """Positions an earlier run held overnight. Nothing is managed until ``resume``."""
        out = []
        for pid, state in self.risk.store.open_positions(self.cfg.mode).items():
            try:
                out.append(codec.loads(state))
            except (ValueError, KeyError, TypeError) as exc:
                log.exception("saved position %s is unreadable", pid)
                self.alerter.send(Alert(Level.CRITICAL, f"Cannot restore overnight position {pid}", repr(exc)))
        last = max((int(p.pid[1:]) for p in out), default=0)
        day = self.clock.now().date().isoformat()
        self._ids = itertools.count(max(last, self.risk.store.last_trade_number(day)) + 1)
        return out

    def resume(self, pos: ManagedPosition) -> None:
        """Manage a saved position again. Its stop order is placed once the market is open."""
        if pos.state is not PosState.EXITING:
            pos.state = PosState.OPEN
        pos.stop_hit_ns = 0  # monotonic time of the previous process
        self.positions[pos.pid] = pos
        self.subscribe(pos.traded)
        today = self.clock.now().date().isoformat()
        if pos.day != today:
            self._new_day(pos, today)

    def tracked_net(self, product: str | None = None) -> dict[int, int]:
        net: dict[int, int] = {}
        for p in self.positions.values():
            if p.open_qty and product in (None, p.product):
                net[p.traded.token] = net.get(p.traded.token, 0) + p.open_qty * p.side.sign
        return net
