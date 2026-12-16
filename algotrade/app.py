"""Wiring and the single-threaded event loop.

Producers (Kite WebSocket thread, timer) put events on one queue; the main
loop processes them in order. Per tick the order is: update market data ->
paper fills -> stop/target checks (exits first) -> strategies.
"""

from __future__ import annotations

import logging
import os
import queue
import time as _time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .alerts import Alert, Alerter, CompositeAlerter, Level, LogAlerter, TelegramAlerter
from .clock import Clock, SystemClock
from .config import AppConfig, InstrumentConfig
from .execution.broker import Broker, BrokerError
from .execution.engine import ExecutionEngine, ManagedPosition
from .execution.paper import PaperBroker
from .marketdata.health import FeedHealth, FeedState
from .marketdata.store import MarketDataStore
from .models import BrokerPosition, Instrument, Tick
from .risk.manager import RiskManager
from .risk.squareoff import Phase, SquareOffManager
from .risk.store import RiskStore
from .strategy.engine import StrategyEngine, load_strategy_class
from .strategy.options import OptionChain

log = logging.getLogger("algotrade.app")


@dataclass
class _Ticks:
    ticks: list[Tick]


@dataclass
class _FeedState:
    state: FeedState


class TradingApp:
    TIMER_S = 0.25

    def __init__(self, cfg: AppConfig, clock: Clock, store: MarketDataStore, broker: Broker, risk: RiskManager,
                 alerter: Alerter, chain: OptionChain | None = None,
                 instrument_cfg: dict[int, InstrumentConfig] | None = None, subscribe=None):
        self.cfg = cfg
        self.clock = clock
        self.store = store
        self.broker = broker
        self.risk = risk
        self.alerter = alerter
        self.paper = broker if isinstance(broker, PaperBroker) else None
        self._subscribe_feed = subscribe or (lambda tokens: None)
        self.engine = ExecutionEngine(cfg, store, broker, risk, clock, alerter, chain, instrument_cfg,
                                      subscribe=self._subscribe, on_closed=self._on_closed)
        self.strategies = StrategyEngine(store, clock, self._port(), self.engine.on_signal, alerter)
        self.squareoff = SquareOffManager(self.engine, broker, risk, cfg.session, clock, alerter)
        self.events: queue.Queue = queue.Queue()
        self._running = False
        self._next_poll = 0
        self._next_reconcile = 0
        self._mismatch_strikes = 0
        self._stale_alerted: set[int] = set()

    def _port(self):
        eng = self.engine

        class Port:
            def positions(self, strategy=None):
                return eng.views(strategy)

            def tighten_stop(self, strategy, token, level):
                return eng.tighten_stop(strategy, token, level)

            def exit_position(self, strategy, token, reason):
                return eng.exit_position(strategy, token, reason)

        return Port()

    def _subscribe(self, inst: Instrument) -> None:
        if inst.token not in self.store.instruments or inst.token not in self.store.health.watched:
            self.store.add_instrument(inst)
        self._subscribe_feed([inst.token])

    def _on_closed(self, pos: ManagedPosition, net: float) -> None:
        if pos.strategy != "adopted":
            self.strategies.notify_closed(pos.strategy, pos.underlying.token, net, pos.exit_reason)

    # ---- producers (thread-safe) -----------------------------------------
    def post_ticks(self, ticks: list[Tick]) -> None:
        self.events.put(_Ticks(ticks))

    def post_feed_state(self, state: FeedState) -> None:
        self.events.put(_FeedState(state))

    # ---- startup ----------------------------------------------------------
    def startup_checks(self) -> None:
        """Adopt and exit positions left open by a previous run; align risk counters."""
        try:
            open_pos = [p for p in self.broker.positions() if p.product == "MIS" and p.net_qty != 0]
            realized = sum(p.realised_pnl for p in self.broker.positions() if p.product == "MIS")
        except BrokerError as exc:
            self.alerter.send(Alert(Level.CRITICAL, "Cannot read positions at startup", str(exc)))
            self.risk.block("startup position check failed")
            return
        if hasattr(self.broker, "today_entry_count"):
            try:
                self.risk.reconcile_with_broker(self.broker.today_entry_count(), realized)
            except BrokerError as exc:
                log.warning("broker trade count unavailable: %s", exc)
        for bp in open_pos:
            pos = self.engine.adopt(bp, "open at startup (stop levels from a previous run are unknown)")
            self.engine.begin_exit(pos, "STARTUP_RECOVERY")
        self.strategies.start()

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

    def on_tick(self, tick: Tick) -> None:
        candles, gaps = self.store.on_tick(tick)
        if self.paper:
            self.paper.on_tick(tick)
        self._pump_orders()
        self.engine.on_tick(tick)
        for g in gaps:
            log.warning("missing candles token=%s tf=%s: %s", g.token, g.timeframe,
                        [m.strftime("%H:%M") for m in g.missing_starts])
        for c in candles:
            self.strategies.on_candle(c, tick.recv_mono_ns)
        self.strategies.on_tick(tick)
        self._pump_orders()

    def on_timer(self) -> None:
        now = self.clock.now()
        mono = self.clock.monotonic_ns()
        self.risk.ensure_day()
        candles, _ = self.store.close_due(now)
        for c in candles:
            self.strategies.on_candle(c, mono)
        self._pump_orders()
        self.engine.on_timer()
        self._pump_orders()
        self.risk.update_unrealized(self.engine.unrealized())
        if (self.risk.state.kill and self.cfg.risk.square_off_on_daily_loss
                and self.squareoff.phase is Phase.IDLE and self.engine.active()):
            self.squareoff.start(f"kill switch: {self.risk.state.kill_reason}")
        self.squareoff.on_timer()
        if mono >= self._next_poll:
            self.engine.poll_orders()
            self._next_poll = mono + int(self.cfg.execution.order_poll_interval_s * 1e9)
        if mono >= self._next_reconcile:
            self.reconcile()
            self._next_reconcile = mono + int(self.cfg.execution.reconcile_interval_s * 1e9)
        self._check_staleness(mono, now)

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
        """Compare broker MIS positions with ours. A mismatch that persists across
        two checks blocks entries and is exited (exposure we don't know about)."""
        if self.squareoff.phase is not Phase.IDLE:
            return  # square-off does its own, stricter reconciliation
        try:
            broker_pos = [p for p in self.broker.positions() if p.product == "MIS"]
        except BrokerError as exc:
            log.warning("reconcile: positions unavailable: %s", exc)
            return
        mine = self.engine.tracked_net()
        theirs = {p.instrument.token: p for p in broker_pos if p.net_qty}
        tokens = set(mine) | set(theirs)
        diffs = {t: (theirs[t].net_qty if t in theirs else 0) - mine.get(t, 0) for t in tokens}
        diffs = {t: d for t, d in diffs.items() if d}
        if not diffs or self.engine.has_live_orders():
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
        self.alerter.send(Alert(Level.CRITICAL, "Broker position mismatch: entries blocked", detail))
        for t, d in diffs.items():
            bp = theirs.get(t)
            if bp and (d > 0) == (bp.net_qty > 0) and abs(bp.net_qty) > abs(mine.get(t, 0)):
                pos = self.engine.adopt(BrokerPosition(bp.instrument, d, bp.avg_price, bp.product),
                                        "unknown exposure at broker")
                self.engine.begin_exit(pos, "RECONCILE_UNKNOWN_EXPOSURE")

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


def build_kite_app(cfg: AppConfig) -> tuple[TradingApp, object]:
    from kiteconnect import KiteConnect

    from .execution.kite_broker import KiteBroker, instrument_from_kite
    from .marketdata.kite_feed import HistoricalLoader, KiteFeed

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
    store = MarketDataStore(health, cfg.candle_history, cfg.session.market_open, cfg.session.market_close)

    # instruments
    exchanges = {ic.symbol.split(":")[0] for ic in cfg.instruments} | {ic.options_exchange for ic in cfg.instruments if ic.options_name}
    master: dict[str, Instrument] = {}
    options: list[Instrument] = []
    option_names = {ic.options_name for ic in cfg.instruments if ic.options_name}
    for ex in exchanges:
        for d in kite.instruments(ex):
            inst = instrument_from_kite(d)
            master[inst.key] = inst
            if inst.is_option and inst.name in option_names:
                options.append(inst)
    chain = OptionChain(options) if options else None

    risk_store = RiskStore(Path(cfg.data_dir) / "risk.sqlite")
    risk = RiskManager(cfg.risk, cfg.session, risk_store, clock, alerter)
    if cfg.is_live:
        broker: Broker = KiteBroker(kite, clock, live=True)
    else:
        broker = PaperBroker(store.ltp, clock, cfg.paper.slippage_ticks, cfg.paper.partial_fill_ratio)

    feed_ref: dict = {}
    app = TradingApp(cfg, clock, store, broker, risk, alerter, chain, subscribe=lambda toks: feed_ref["f"].subscribe(toks))
    feed = KiteFeed(api_key, access_token, clock, app.post_ticks, app.post_feed_state,
                    broker.on_kite_order_update if isinstance(broker, KiteBroker) else None)
    feed_ref["f"] = feed

    loader = HistoricalLoader(kite)
    now = clock.now()
    icfg: dict[int, InstrumentConfig] = {}
    sym_to_token: dict[str, int] = {}
    for ic in cfg.instruments:
        inst = master.get(ic.symbol)
        if inst is None:
            raise SystemExit(f"Instrument {ic.symbol} not found in Kite instrument master")
        store.add_instrument(inst, ic.timeframes)
        icfg[inst.token] = ic
        sym_to_token[ic.symbol] = inst.token
        for tf in ic.timeframes:
            n = store.preload(inst.token, tf, loader.load(inst, tf, now, cfg.warmup_days), now)
            log.info("warm-up %s %sm: %d candles", ic.symbol, tf, n)
    app.engine.instrument_cfg = icfg

    from datetime import time as dtime
    for sc in cfg.strategies:
        klass = load_strategy_class(sc["class"])
        tokens = [sym_to_token[s] for s in sc["symbols"]]
        windows = [(dtime.fromisoformat(a), dtime.fromisoformat(b)) for a, b in sc.get("windows", [])]
        app.strategies.add(klass(sc["name"], tokens, sc.get("params", {}), windows))

    feed.subscribe(list(sym_to_token.values()))
    return app, feed


def run(cfg: AppConfig) -> None:
    app, feed = build_kite_app(cfg)
    log.info("Starting in %s mode", cfg.mode.upper())
    app.startup_checks()
    feed.start()
    try:
        app.run_forever()
    except KeyboardInterrupt:
        open_pos = app.status()["open_positions"]
        if open_pos:
            app.alerter.send(Alert(Level.CRITICAL, "AlgoTrade stopped with open positions",
                                   f"{open_pos}. Stops are no longer monitored; close them in Kite."))
        else:
            log.info("Stopped. No open positions.")
    finally:
        feed.stop()
        app.risk.store.close()
