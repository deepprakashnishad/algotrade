"""Wiring and the single-threaded event loop.

Producers (Kite WebSocket thread, timer) put events on one queue; the main
loop processes them in order. Per tick the order is: update market data ->
paper fills -> stop/target checks (exits first) -> strategies.
"""

from __future__ import annotations

import logging
import os
import queue
from collections import deque
from concurrent.futures import Future
import time as _time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .alerts import Alert, Alerter, CompositeAlerter, Level, LogAlerter, TelegramAlerter
from .clock import Clock, SystemClock
from .config import AppConfig, ConfigError, InstrumentConfig
from .execution.broker import Broker, BrokerError
from .execution.engine import ExecutionEngine, ManagedPosition
from .execution.paper import PaperBroker
from .journal import StrategyDB, trade_row
from .marketdata.health import FeedHealth, FeedState
from .marketdata.kite_feed import HISTORY_TIMEFRAMES, history_days
from .market_sessions import BLOCKED, EntryGate
from .marketdata.store import MarketDataStore
from .models import CNC, MIS, BrokerPosition, Instrument, Tick
from .risk.manager import RiskManager
from .risk.squareoff import Phase, SquareOffManager
from .risk.store import RiskStore
from .strategy.engine import StrategyEngine, load_strategy_class
from .strategy.instances import instances, strategy_id
from .strategy.options import NoContract, OptionChain
from .strategy.stops import PriceRef
from .timeframes import DAY_MIN

log = logging.getLogger("algotrade.app")


@dataclass
class _Ticks:
    ticks: list[Tick]


@dataclass
class _FeedState:
    state: FeedState


@dataclass
class _Command:
    fn: object
    future: Future


@dataclass
class _Backfill:
    token: int
    timeframe: int
    candles: list


class _Recording:
    """Alerter wrapper that keeps recent alerts for the dashboard."""

    def __init__(self, inner: Alerter, sink: deque, clock: Clock):
        self.inner, self.sink, self.clock = inner, sink, clock

    def send(self, alert: Alert) -> None:
        alert.at = alert.at or self.clock.now()
        self.sink.append(alert)
        self.inner.send(alert)


class TradingApp:
    TIMER_S = 0.25

    def __init__(self, cfg: AppConfig, clock: Clock, store: MarketDataStore, broker: Broker, risk: RiskManager,
                 alerter: Alerter, chain: OptionChain | None = None,
                 instrument_cfg: dict[int, InstrumentConfig] | None = None, subscribe=None,
                 journal: StrategyDB | None = None):
        self.cfg = cfg
        self.journal = journal  # trades of strategies that don't write their own rows
        self._strategy_ids: dict[str, str] = {}  # instance name -> name in the journal
        self.clock = clock
        self.store = store
        self.broker = broker
        self.risk = risk
        self.recent_alerts: deque = deque(maxlen=50)
        alerter = _Recording(alerter, self.recent_alerts, clock)
        self.alerter = alerter
        self.paper = broker if isinstance(broker, PaperBroker) else None
        self._subscribe_feed = subscribe or (lambda tokens: None)
        self.engine = ExecutionEngine(cfg, store, broker, risk, clock, alerter, chain, instrument_cfg,
                                      subscribe=self._subscribe, on_closed=self._on_closed)
        self.engine.on_rejected = self._on_rejected
        self.market_sessions = cfg.sessions()
        self.strategies = StrategyEngine(store, clock, self._port(), self.engine.on_signal, alerter)
        self.squareoff = SquareOffManager(self.engine, broker, risk, cfg.session, clock, alerter)
        self.events: queue.Queue = queue.Queue()
        self._running = False
        self._next_poll = 0
        self._next_reconcile = 0
        self._mismatch_strikes = 0
        self._stale_alerted: set[int] = set()
        self.backfill_provider = None  # callable(token, tf, since, now); posts results via post_backfill
        self.latest_snapshot: dict = {}
        self._next_snapshot = 0
        self._was_connected = False
        self._orders_expired = None  # day on which the paper broker's day orders were cancelled
        self._shared: dict = {}  # state shared by strategy instances (see add_strategy)

    def add_strategy(self, strategy, journal_name: str | None = None, gate: EntryGate | None = None) -> None:
        """``gate``: the market sessions it may open positions in; default: all."""
        gate = gate or self.market_sessions.gate(None)
        self.engine.gates[strategy.name] = gate
        self._strategy_ids[strategy.name] = journal_name or strategy.name
        s = self.cfg.session
        strategy.configure_runtime({
            "run_mode": self.cfg.mode, "data_dir": self.cfg.data_dir, "charges": self.cfg.charges,
            "session_open": s.market_open.strftime("%H:%M"), "square_off": s.square_off,
            "last_entry": s.last_entry, "shared": self._shared, "journal": self.journal, "entry_gate": gate,
        })
        self.strategies.add(strategy)

    def _port(self):
        eng = self.engine

        class Port:
            def positions(self, strategy=None):
                return eng.views(strategy)

            def tighten_stop(self, strategy, token, level):
                return eng.tighten_stop(strategy, token, level)

            def exit_position(self, strategy, token, reason):
                return eng.exit_position(strategy, token, reason)

            def submit(self, signal):
                pos, reason = eng.submit(signal)
                return pos is not None, reason

            def select_option(self, token, direction, spec):
                inst, icfg, price = app.store.instruments[token], eng.instrument_cfg.get(token), app.store.ltp(token)
                if eng.chain is None or icfg is None or not icfg.options_name or price is None:
                    raise NoContract(f"options not configured for {inst.tradingsymbol}")
                return eng.chain.select(icfg.options_name, price, direction, spec, app.clock.now().date(),
                                        icfg.strike_step)

            def watch(self, instrument, timeframes):
                app._subscribe(instrument)
                app.store.add_instrument(instrument, timeframes)

            def data_fresh(self, token):
                return app.store.health.entries_allowed([token], app.clock.monotonic_ns())

        app = self
        return Port()

    def _subscribe(self, inst: Instrument) -> None:
        if inst.token not in self.store.instruments or inst.token not in self.store.health.watched:
            self.store.add_instrument(inst)
        self._subscribe_feed([inst.token])

    def _on_closed(self, pos: ManagedPosition, rec) -> None:
        if pos.strategy == "adopted":
            return
        if rec is None:
            self.strategies.notify_closed(pos.strategy, pos.underlying.token, 0.0, "ENTRY_NOT_FILLED", None)
        else:
            self._journal(pos, rec)
            self.strategies.notify_closed(pos.strategy, pos.underlying.token, rec.net_pnl, pos.exit_reason, rec)

    def _on_rejected(self, sig, reason: str) -> None:
        if self.journal is None or not reason.startswith(BLOCKED):
            return
        s, inst = self.strategies.get(sig.strategy), self.store.instruments.get(sig.token)
        self.journal.record_rejected_signal(
            strategy=sig.strategy, profile=s.profile.name if s and s.profile else "", token=sig.token,
            symbol=inst.tradingsymbol if inst else str(sig.token), ts=self.clock.now(), signal_ts=sig.ts,
            direction=sig.direction.name, price=self.store.ltp(sig.token), reason=reason)

    def _journal(self, pos: ManagedPosition, rec) -> None:
        s = self.strategies.get(pos.strategy)
        if self.journal is None or pos.signal is None or (s is not None and s.own_journal):
            return
        # A position can outlive its strategy in the config: it is still journalled, by name.
        same_price = pos.tracker_ref is PriceRef.TRADED or pos.traded.token == pos.underlying.token
        pos.saw(rec.entry_price)
        pos.saw(rec.exit_price)
        try:
            self.journal.journal_trade(trade_row(
                rec, trade_id=f"{pos.strategy}-{rec.exit_time:%Y%m%d%H%M%S}-{pos.pid}-{self.cfg.mode}",
                strategy_id=self._strategy_ids.get(pos.strategy, pos.strategy.split(":")[0]),
                version=s.version if s else "", profile=s.profile.name if s and s.profile else "",
                timeframes={r: str(tf) for r, tf in s.role_timeframes.items()} if s else {},
                mode="REAL", run_mode=self.cfg.mode, token=pos.traded.token, symbol=pos.traded.tradingsymbol,
                signal=pos.signal, decision_price=pos.signal_traded_price,
                initial_stop=rec.meta.get("initial_stop") if same_price else None, high=pos.high, low=pos.low))
        except Exception as exc:  # the position is closed: a journal problem must not stop trading
            log.exception("trade %s was not journalled", pos.pid)
            self.alerter.send(Alert(Level.WARNING, f"Trade {pos.pid} is missing from the journal", repr(exc)))

    # ---- producers (thread-safe) -----------------------------------------
    def post_ticks(self, ticks: list[Tick]) -> None:
        self.events.put(_Ticks(ticks))

    def post_feed_state(self, state: FeedState) -> None:
        self.events.put(_FeedState(state))

    def post_command(self, fn) -> Future:
        """Run ``fn()`` on the event loop thread (dashboard controls). Returns a Future."""
        fut: Future = Future()
        self.events.put(_Command(fn, fut))
        return fut

    def post_backfill(self, token: int, timeframe: int, candles: list) -> None:
        self.events.put(_Backfill(token, timeframe, candles))

    def request_backfill(self, tokens: list[int] | None = None) -> None:
        """Ask the (optional) backfill provider for candles missed during a gap or
        disconnect. Runs off the event loop; results come back as events."""
        if self.backfill_provider is None:
            return
        now = self.clock.now()
        for token in tokens or list(self.store.instruments):
            for tf in self.store.timeframes(token):
                if tf >= DAY_MIN:
                    continue  # loaded at every start; a gap in the feed doesn't lose a whole day
                last = self.store.candles(token, tf, n=1)
                since = last[-1].start if last else None
                self.backfill_provider(token, tf, since, now)

    # ---- startup ----------------------------------------------------------
    def startup_checks(self) -> None:
        """Resume positions held overnight, adopt and exit MIS positions left open by a
        previous run, align risk counters."""
        saved = self.engine.load_saved()
        if self.paper:
            for pos in saved:
                self.paper.restore_position(pos.traded, pos.open_qty * pos.side.sign, pos.entry_avg)
        try:
            at_broker = self.broker.positions()
            open_pos = [p for p in at_broker if p.product == MIS and p.net_qty != 0]
            realized = sum(p.realised_pnl for p in at_broker if p.product == MIS)
        except BrokerError as exc:
            self.alerter.send(Alert(Level.CRITICAL, "Cannot read positions at startup", str(exc)))
            self.risk.block("startup position check failed")
            return
        self._resume(saved, at_broker)
        if hasattr(self.broker, "today_entry_count"):
            try:
                self.risk.reconcile_with_broker(self.broker.today_entry_count(), realized)
            except BrokerError as exc:
                log.warning("broker trade count unavailable: %s", exc)
        try:
            resting = self.broker.open_orders()
        except BrokerError as exc:
            resting = []
            self.alerter.send(Alert(Level.CRITICAL, "Cannot read open orders at startup", str(exc)))
            self.risk.block("startup order check failed")
        used: set[str] = set()
        for bp in open_pos:
            exit_side = "SELL" if bp.net_qty > 0 else "BUY"
            match = next((o for o in resting if o.tradingsymbol == bp.instrument.tradingsymbol
                          and o.exchange == bp.instrument.exchange and o.side.value == exit_side
                          and o.order_id not in used), None)
            if match:
                used.add(match.order_id)
            pos = self.engine.adopt(bp, "open at startup (the previous run's trade state is not resumed)", match)
            self.engine.begin_exit(pos, "STARTUP_RECOVERY")
        for o in resting:  # stale entry orders from a previous run
            if o.order_id not in used and o.tag.startswith("AT"):
                try:
                    self.broker.cancel_order(o.order_id)
                    self.alerter.send(Alert(Level.WARNING, f"Cancelled leftover order {o.tradingsymbol}",
                                            f"{o.side.value} {o.quantity} ({o.order_type.value})"))
                except BrokerError as exc:
                    self.alerter.send(Alert(Level.CRITICAL, f"Cannot cancel leftover order {o.order_id}", str(exc)))
        self.strategies.start()

    def _resume(self, saved: list[ManagedPosition], at_broker: list[BrokerPosition]) -> None:
        held = {p.instrument.token: p.net_qty for p in at_broker if p.product == CNC}
        for pos in saved:
            sym, want, have = pos.traded.tradingsymbol, pos.open_qty, held.get(pos.traded.token, 0)
            if have < want:
                self.engine.forget_saved(pos)
                self.alerter.send(Alert(Level.CRITICAL, f"{sym} is no longer held as expected",
                                        f"saved {want}, broker has {have}. AlgoTrade stops managing it; check it in Kite."))
                continue
            self.engine.resume(pos)
            stop = f"{pos.tracker.stop:.2f}" if pos.tracker else "none"
            self.alerter.send(Alert(Level.INFO, f"Resumed overnight position {sym}",
                                    f"{want} @ {pos.entry_avg:.2f}, stop {stop}"))
            if self.strategies.get(pos.strategy) is None:
                self.alerter.send(Alert(Level.WARNING, f"{sym} is held for {pos.strategy}, which is not running",
                                        "Its stop and target stay active, but the strategy's own exits don't."))

    # ---- loop -------------------------------------------------------------
    def run_forever(self) -> None:
        self._running = True
        next_timer = _time.monotonic()
        while self._running:
            timeout = max(0.0, next_timer - _time.monotonic())
            try:
                ev = self.events.get(timeout=timeout)
                self._handle(ev)
                while True:  # drain backlog before timer work
                    self._handle(self.events.get_nowait())
            except queue.Empty:
                pass
            if _time.monotonic() >= next_timer:
                self.on_timer()
                next_timer = _time.monotonic() + self.TIMER_S

    def stop(self) -> None:
        self._running = False

    def step(self) -> None:
        """Process queued events and one timer pass (tests / replay)."""
        while True:
            try:
                self._handle(self.events.get_nowait())
            except queue.Empty:
                break
        self.on_timer()

    def _handle(self, ev) -> None:
        if isinstance(ev, _Ticks):
            for t in ev.ticks:
                self.on_tick(t)
        elif isinstance(ev, _FeedState):
            self._on_feed_state(ev.state)
        elif isinstance(ev, _Command):
            if ev.future.set_running_or_notify_cancel():
                try:
                    ev.future.set_result(ev.fn())
                except Exception as exc:
                    ev.future.set_exception(exc)
        elif isinstance(ev, _Backfill):
            n = self.store.backfill(ev.token, ev.timeframe, ev.candles, self.clock.now())
            log.info("backfilled %d candles for %s %sm", n, ev.token, ev.timeframe)
            self.strategies.on_backfill(ev.token)

    def on_tick(self, tick: Tick) -> None:
        before = self.store.out_of_order
        candles, gaps = self.store.on_tick(tick)
        if self.store.out_of_order != before:
            return  # out-of-order tick dropped
        if self.paper:
            self.paper.on_tick(tick)
        self._pump_orders()
        self.engine.on_tick(tick)
        for g in gaps:
            log.warning("missing candles token=%s tf=%s: %s", g.token, g.timeframe,
                        [m.strftime("%H:%M") for m in g.missing_starts])
            self.strategies.on_data_gap(g.token, g.timeframe, g.missing_starts)
        if gaps:
            self.request_backfill(sorted({g.token for g in gaps}))
        for c in candles:
            self.strategies.on_candle(c, tick.recv_mono_ns)
        if candles:
            self.strategies.on_batch_end()
        self.strategies.on_tick(tick)
        self._pump_orders()

    def on_timer(self) -> None:
        now = self.clock.now()
        mono = self.clock.monotonic_ns()
        self.risk.ensure_day()
        if self.paper and now.time() >= self.cfg.session.market_close and self._orders_expired != now.date():
            self._orders_expired = now.date()
            self.paper.end_of_day()
        candles, _ = self.store.close_due(now)
        for c in candles:
            self.strategies.on_candle(c, mono)
        if candles:
            self.strategies.on_batch_end()
        self._pump_orders()
        self.engine.on_timer()
        self._pump_orders()
        self.risk.update_unrealized(self.engine.unrealized())
        if (self.risk.state.kill and self.cfg.risk.square_off_on_daily_loss
                and self.squareoff.phase is Phase.IDLE and self.engine.active()):
            self.squareoff.start(f"kill switch: {self.risk.state.kill_reason}", overnight_too=True)
        self.squareoff.on_timer()
        if mono >= self._next_poll:
            self.engine.poll_orders()
            self._next_poll = mono + int(self.cfg.execution.order_poll_interval_s * 1e9)
        if mono >= self._next_reconcile:
            self.reconcile()
            self._next_reconcile = mono + int(self.cfg.execution.reconcile_interval_s * 1e9)
        self._check_staleness(mono, now)
        if mono >= self._next_snapshot:
            self.latest_snapshot = self.snapshot()  # atomic swap; read by the dashboard thread
            self._next_snapshot = mono + 1_000_000_000

    def _pump_orders(self) -> None:
        for _ in range(10):
            ups = self.broker.drain_updates()
            if not ups:
                return
            for u in ups:
                self.engine.on_order_update(u)

    # ---- monitoring -------------------------------------------------------
    def _on_feed_state(self, state: FeedState) -> None:
        if self.store.health.set_state(state, self.clock.monotonic_ns()):
            if state is FeedState.CONNECTED:
                self.alerter.send(Alert(Level.INFO, "Market data connected"))
                if self._was_connected:
                    self.request_backfill()  # recover candles missed while disconnected
                self._was_connected = True
            else:
                lvl = Level.CRITICAL if self.engine.active() else Level.WARNING
                self.alerter.send(Alert(lvl, f"Market data {state.value}",
                                        "New entries blocked. Open positions: "
                                        f"{len(self.engine.active())} (stops need live ticks)"))

    def _check_staleness(self, mono: int, now: datetime) -> None:
        s = self.cfg.session
        if not (s.market_open <= now.time() < s.market_close):
            return
        stale = set(self.store.health.stale_tokens(mono))
        for t in stale - self._stale_alerted:
            sym = self.store.instruments[t].tradingsymbol if t in self.store.instruments else t
            self.alerter.send(Alert(Level.WARNING, f"Stale market data: {sym}",
                                    f"no tick for > {self.store.health.stale_after_s}s"))
        self._stale_alerted = stale

    def reconcile(self) -> None:
        """Compare broker positions with ours. A mismatch that persists across two
        checks blocks entries, and unknown MIS exposure is exited. CNC is compared
        only for stocks we hold overnight: the rest are the owner's own shares."""
        if self.squareoff.phase is not Phase.IDLE:
            return  # square-off does its own, stricter reconciliation
        try:
            broker_pos = self.broker.positions()
        except BrokerError as exc:
            log.warning("reconcile: positions unavailable: %s", exc)
            return
        mine = self.engine.tracked_net()
        held = self.engine.tracked_net(CNC)  # one position per stock, so one product per token
        theirs = {p.instrument.token: p for p in broker_pos
                  if p.net_qty and p.product == (CNC if p.instrument.token in held else MIS)}
        tokens = set(mine) | set(theirs)
        diffs = {t: (theirs[t].net_qty if t in theirs else 0) - mine.get(t, 0) for t in tokens}
        diffs = {t: d for t, d in diffs.items() if d}
        if not diffs or self.engine.has_live_orders(MIS):
            if not diffs:
                self._mismatch_strikes = 0
                if self.risk.block_reason == "broker position mismatch":
                    self.risk.unblock()
            return
        self._mismatch_strikes += 1
        if self._mismatch_strikes < 2:
            return
        self.risk.block("broker position mismatch")
        detail = ", ".join(f"{self.store.instruments.get(t).tradingsymbol if t in self.store.instruments else t}: "
                           f"broker {theirs[t].net_qty if t in theirs else 0} vs app {mine.get(t, 0)}"
                           for t in diffs)
        if self._mismatch_strikes % 20 == 2:
            self.alerter.send(Alert(Level.CRITICAL, "Broker position mismatch: entries blocked", detail))
        for t, d in diffs.items():
            bp = theirs.get(t)
            if bp and bp.product == MIS and (d > 0) == (bp.net_qty > 0) and abs(bp.net_qty) > abs(mine.get(t, 0)):
                pos = self.engine.adopt(BrokerPosition(bp.instrument, d, bp.avg_price, bp.product),
                                        "unknown exposure at broker")
                self.engine.begin_exit(pos, "RECONCILE_UNKNOWN_EXPOSURE")

    def snapshot(self) -> dict:
        snap = self.status()
        snap["strategies"] = self.strategies.snapshots()
        snap["positions"] = self.engine.position_rows()
        snap["alerts"] = [{"level": a.level.value, "title": a.title, "detail": a.detail,
                           "at": a.at.isoformat(timespec="seconds") if a.at else None} for a in self.recent_alerts]
        return snap

    def status(self) -> dict:
        st = self.risk.state
        return {
            "time": self.clock.now().isoformat(timespec="seconds"),
            "mode": self.cfg.mode,
            "feed": self.store.health.state.value,
            "trades_today": st.trades,
            "realized_net": round(st.realized, 2),
            "unrealized": round(self.risk.unrealized, 2),
            "kill_switch": st.kill_reason if st.kill else None,
            "entries_blocked": self.risk.block_reason,
            "square_off": self.squareoff.phase.value,
            "square_off_at": self.squareoff.square_off_at(self.clock.now()).isoformat(timespec="seconds"),
            "open_positions": [(p.pid, p.traded.tradingsymbol, p.open_qty, p.state.value) for p in self.engine.active()],
            "latency": self.engine.latency.summary(),
        }


# ==========================================================================
# Live wiring (Kite)
# ==========================================================================
def build_alerter(cfg: AppConfig) -> Alerter:
    alerters: list[Alerter] = [LogAlerter()]
    token = os.environ.get(cfg.alerts.telegram_bot_token_env)
    chat = os.environ.get(cfg.alerts.telegram_chat_id_env)
    if token and chat:
        alerters.append(TelegramAlerter(token, chat))
    return CompositeAlerter(*alerters)


WATCHLIST_FILE = "watchlist_changes.json"


def _watchlist_changes(cfg: AppConfig) -> dict:
    import json
    p = Path(cfg.data_dir) / WATCHLIST_FILE
    return json.loads(p.read_text()) if p.exists() else {"added": [], "removed": []}


def _save_watchlist_changes(cfg: AppConfig, changes: dict) -> None:
    import json
    p = Path(cfg.data_dir) / WATCHLIST_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(changes, indent=2))


def strategy_symbols(cfg: AppConfig, sc: dict) -> list[str]:
    """A strategy's symbols: explicit ``symbols``, else its watchlist, plus
    symbols added from the dashboard, minus symbols removed there."""
    syms = list(sc.get("symbols") or [w["symbol"] for w in sc.get("params", {}).get("watchlist", [])])
    ch = _watchlist_changes(cfg)
    syms += [x for x in ch["added"] if x not in syms]
    return [x for x in syms if x not in ch["removed"]]


def journal_path(cfg: AppConfig) -> Path:
    """One journal for every strategy: ``<data_dir>/strategy.sqlite``, or the ``db_path``
    set for a strategy that keeps its own."""
    own = next((sc["params"]["db_path"] for sc in cfg.strategies if sc.get("params", {}).get("db_path")), None)
    return Path(own) if own else Path(cfg.data_dir) / "strategy.sqlite"


@dataclass
class StrategyPlan:
    entry: dict  # the [[strategies]] table
    klass: type
    instances: list

    @property
    def timeframes(self) -> list[int]:
        return sorted({tf.minutes for i in self.instances for tf in i.timeframes.values()})

    def history(self) -> dict[int, int]:
        """Candle length -> completed candles needed."""
        out: dict[int, int] = {}
        for inst in self.instances:
            need = self.klass.history_candles(inst.params)
            for role, tf in inst.timeframes.items():
                out[tf.minutes] = max(out.get(tf.minutes, 0), need[role])
        return out


def plan_strategies(cfg: AppConfig) -> list[StrategyPlan]:
    """Every strategy instance that will trade, checked before anything starts. Entries with
    ``replay_only = true`` are left out: they get no data, no signals and no orders."""
    plans = []
    for sc in cfg.strategies:
        if sc.get("replay_only"):
            continue
        klass = load_strategy_class(sc["class"])
        try:
            plan = StrategyPlan(sc, klass, instances(sc, klass, cfg.trading_profiles))
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        for inst in plan.instances:
            if cfg.is_live and not inst.profile.live_enabled:
                raise ConfigError(f"{inst.name}: live trading is not available for profile {inst.profile.name}")
            for role, tf in inst.timeframes.items():
                if tf.minutes not in HISTORY_TIMEFRAMES:
                    raise ConfigError(f"{inst.name}: Kite has no {tf} history for {role}")
        plans.append(plan)
    return plans


def build_kite_app(cfg: AppConfig) -> tuple[TradingApp, object]:
    from datetime import time as dtime

    from kiteconnect import KiteConnect

    from .execution.kite_broker import KiteBroker, instrument_from_kite
    from .marketdata.kite_feed import BackfillWorker, HistoricalLoader, KiteFeed

    try:
        plans = plan_strategies(cfg)
    except ConfigError as exc:
        raise SystemExit(str(exc)) from None
    api_key = os.environ.get(cfg.kite_api_key_env)
    if not api_key:
        raise SystemExit(f"Set {cfg.kite_api_key_env}")
    token_file = Path(cfg.kite_access_token_file)
    if not token_file.exists():
        raise SystemExit("No access token. Run: python -m algotrade login")
    access_token = token_file.read_text().strip()
    kite = KiteConnect(api_key=api_key)
    kite.set_access_token(access_token)

    clock = SystemClock()
    alerter = build_alerter(cfg)
    health = FeedHealth(stale_after_s=cfg.risk.stale_tick_seconds)
    need: dict[int, int] = {}  # timeframe -> completed candles the strategies need
    for plan in plans:
        for tf, n in plan.history().items():
            need[tf] = max(need.get(tf, 0), n)
    store = MarketDataStore(health, max([cfg.candle_history, *need.values()]), cfg.session.market_open, cfg.session.market_close)

    # Strategy watchlists subscribe to the union of profile role timeframes.
    inst_cfgs = list(cfg.instruments)
    have = {ic.symbol for ic in inst_cfgs}

    for plan in plans:
        role_timeframes = plan.timeframes
        for sym in strategy_symbols(cfg, plan.entry):
            if sym not in have:
                inst_cfgs.append(InstrumentConfig(sym, timeframes=role_timeframes, quantity=1))
                have.add(sym)
            else:
                ic = next(i for i in inst_cfgs if i.symbol == sym)
                ic.timeframes = sorted(set(ic.timeframes) | set(role_timeframes))

    # Kite instrument master: validates every symbol
    exchanges = {ic.symbol.split(":")[0] for ic in inst_cfgs} | {ic.options_exchange for ic in inst_cfgs if ic.options_name}
    master: dict[str, Instrument] = {}
    options: list[Instrument] = []
    option_names = {ic.options_name for ic in inst_cfgs if ic.options_name}
    for ex in exchanges:
        for d in kite.instruments(ex):
            inst = instrument_from_kite(d)
            master[inst.key] = inst
            if inst.is_option and inst.name in option_names:
                options.append(inst)
    chain = OptionChain(options) if options else None
    unknown = [ic.symbol for ic in inst_cfgs if ic.symbol not in master]
    if unknown:
        raise SystemExit(f"Not in the Kite instrument master (check the exchange symbol): {unknown}")

    risk_store = RiskStore(Path(cfg.data_dir) / "risk.sqlite")
    risk = RiskManager(cfg.risk, cfg.session, risk_store, clock, alerter)
    if cfg.is_live:
        broker: Broker = KiteBroker(kite, clock, live=True)
    else:
        broker = PaperBroker(store.ltp, clock, cfg.paper.slippage_ticks, cfg.paper.partial_fill_ratio)

    feed_ref: dict = {}
    app = TradingApp(cfg, clock, store, broker, risk, alerter, chain,
                     subscribe=lambda toks: feed_ref["f"].subscribe(toks),
                     journal=StrategyDB(journal_path(cfg), cfg.mode, cfg.sessions()))
    feed = KiteFeed(api_key, access_token, clock, app.post_ticks, app.post_feed_state,
                    broker.on_kite_order_update if isinstance(broker, KiteBroker) else None)
    feed_ref["f"] = feed

    loader = HistoricalLoader(kite)
    icfg: dict[int, InstrumentConfig] = {}
    sym_to_token: dict[str, int] = {}

    def warm(inst: Instrument, ic: InstrumentConfig) -> None:
        store.add_instrument(inst, ic.timeframes)
        icfg[inst.token] = ic
        sym_to_token[ic.symbol] = inst.token
        for tf in ic.timeframes:
            days = max(cfg.warmup_days, history_days(tf, need[tf]) if tf in need else 0)
            now = clock.now()
            n = store.preload(inst.token, tf, loader.load(inst, tf, now, days, keep_forming=True), now)
            log.info("warm-up %s %sm: %d candles", ic.symbol, tf, n)

    for ic in inst_cfgs:
        warm(master[ic.symbol], ic)
    app.engine.instrument_cfg = icfg
    app.backfill_provider = BackfillWorker(loader, {t: store.instruments[t] for t in store.instruments}, clock,
                                           app.post_backfill)

    for plan in plans:
        sc = plan.entry
        tokens = [sym_to_token[s] for s in strategy_symbols(cfg, sc)]
        windows = [(dtime.fromisoformat(a), dtime.fromisoformat(b)) for a, b in sc.get("windows", [])]
        for inst in plan.instances:
            app.add_strategy(plan.klass(inst.name, tokens, inst.params, windows), strategy_id(sc, plan.klass),
                             app.market_sessions.gate(app.market_sessions.allowed(sc, inst.profile)))

    # Dashboard watchlist controls (run on the event loop thread)
    def add_symbol(symbol: str) -> dict:
        symbol = symbol.strip().upper()
        if ":" not in symbol:
            symbol = f"NSE:{symbol}"
        inst = master.get(symbol)
        if inst is None or inst.exchange != "NSE" or inst.instrument_type.value != "EQ":
            raise ValueError(f"{symbol} is not an NSE equity in the Kite instrument master")
        if symbol not in sym_to_token:
            role_timeframes = sorted(need)
            warm(inst, InstrumentConfig(symbol, timeframes=role_timeframes, quantity=1))
            app.backfill_provider.instruments[inst.token] = inst
            feed.subscribe([inst.token])
        for s in app.strategies.strategies:
            if hasattr(s, "add_token"):
                s.add_token(app.strategies.context(s.name), inst.token)
        ch = _watchlist_changes(cfg)
        ch["removed"] = [x for x in ch["removed"] if x != symbol]
        if symbol not in ch["added"]:
            ch["added"].append(symbol)
        _save_watchlist_changes(cfg, ch)
        return {"added": symbol, "note": "real trading stays disabled until you enable it"}

    def remove_symbol(symbol: str) -> dict:
        symbol = symbol if ":" in symbol else f"NSE:{symbol.upper()}"
        tok = sym_to_token.get(symbol)
        if tok is None:
            raise ValueError(f"{symbol} is not on the watchlist")
        for s in app.strategies.strategies:
            if hasattr(s, "remove_token"):
                s.remove_token(app.strategies.context(s.name), tok)
        ch = _watchlist_changes(cfg)
        ch["added"] = [x for x in ch["added"] if x != symbol]
        if symbol not in ch["removed"]:
            ch["removed"].append(symbol)
        _save_watchlist_changes(cfg, ch)
        return {"removed": symbol}

    app.add_symbol, app.remove_symbol = add_symbol, remove_symbol
    feed.subscribe(list(sym_to_token.values()))
    return app, feed


def run(cfg: AppConfig, config_path: str = "config.toml") -> None:
    today = SystemClock().now().date()
    if today.isoformat() in cfg.session.holidays or today.weekday() >= 5:
        raise SystemExit(f"{today} is not a trading day (weekend or configured exchange holiday).")
    if cfg.dashboard_port:
        from .dashboard import check_port
        check_port(cfg.dashboard_port)  # before anything trades
    app, feed = build_kite_app(cfg)
    log.info("Starting in %s mode", cfg.mode.upper())
    app.startup_checks()
    feed.start()
    dash = None
    if cfg.dashboard_port and app.strategies.strategies:
        from .dashboard import build_dashboard
        dash = build_dashboard(app, cfg, config_path)
        dash.start()
        log.info("Dashboard: %s", dash.url)
    try:
        app.run_forever()
    except KeyboardInterrupt:
        open_pos = app.status()["open_positions"]
        if open_pos:
            held = [p.traded.tradingsymbol for p in app.engine.active() if p.overnight]
            app.alerter.send(Alert(
                Level.CRITICAL, "AlgoTrade stopped with open positions",
                f"{open_pos}. " + ("Broker-side protective stops stay active; close or watch them in Kite."
                                   if cfg.is_live else "Paper stops only work while the app runs.")
                + (f" Held overnight and resumed at the next start: {', '.join(held)}." if held else "")))
        else:
            log.info("Stopped. No open positions.")
    finally:
        feed.stop()
        if dash:
            dash.stop()
        for s in app.strategies.strategies:
            if getattr(s, "db", None):
                s.db.close()
        app.journal.close()
        app.risk.store.close()
