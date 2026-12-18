"""The per-variant state machine: setup -> trigger -> entry -> trade management.

One ``VariantRunner`` per variant (the real V0 and every shadow variant). Each
keeps independent per-stock setup state, positions, stops, targets, counts and
P&L. The same code runs live (ticks) and in historical replay (1-minute bars,
evaluated conservatively; see ``on_bar``).

Lifecycle per stock:
  IDLE -> SETUP (bearish EXECUTION candle passed the mandatory conditions)
       -> [CONFIRM] (confirmation modes only)
       -> ENTRY_PENDING (order submitted) -> IN_TRADE -> IDLE
A setup is consumed by any entry attempt or invalidation and never reused.

Names such as ``on_2m_close``, ``s2``/``s5``/``s15`` and ``mv.s(token, 2)`` come from
the scalping profile. They mean the roles EXECUTION (2), PULLBACK (5) and TREND
(15), whatever candles the profile gives them.

Overnight profiles keep trades open past the session. Their state is saved, so a
restart continues it. Daily or longer EXECUTION candles close after the market
does: such a setup waits for the next candle, i.e. the next trading day, and can
only trigger inside that day's entry window.
"""

from __future__ import annotations

import itertools
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Callable, Protocol

from ... import codec
from ...config import ChargesConfig
from ...execution.validation import round_to_tick
from ...indicators import Snapshot
from ...market_sessions import BLOCKED
from ...marketdata.candles import SESSION_CLOSE
from ...models import Candle, Instrument, Side, Tick
from ...timeframes import Timeframe

from .conditions import BuyRules, Evaluation
from .executors import ClosedInfo, EntryRequest, ExecState, RealExecutor, VirtualBook
from .exits import ExitPolicy
from .filters import FilterContext, evaluate_all, setup_metrics
from .params import StrategyParams, VariantConfig
from ...journal import StockProgress, StrategyDB

log = logging.getLogger("algotrade.strategy.mtf_adx")

_ids = itertools.count(1)


def entry_rules(p: StrategyParams) -> dict:
    """The settings that decide when a setup may be entered, for the journal and dashboard."""
    return {"first_entry": f"{p.first_entry:%H:%M}", "last_entry": f"{p.last_entry:%H:%M}",
            "setup_valid_candles": p.setup_valid_candles, "setup_low_invalidates": p.setup_low_invalidates}


class MarketView(Protocol):
    session_open: str
    charges: ChargesConfig

    def s(self, token: int, tf: int, k: int | None = None) -> list[Snapshot]: ...
    def forming2(self, token: int) -> Candle | None: ...
    def instrument(self, token: int) -> Instrument: ...
    def now(self) -> datetime: ...
    def fresh(self, token: int) -> tuple[bool, str]: ...
    def last_tick(self, token: int) -> Tick | None: ...


@codec.saved
@dataclass
class Setup:
    token: int
    candle: Snapshot
    trigger: float
    stop: float
    created: datetime
    expires: datetime  # end of the last candle that may trigger it (intraday execution only)
    evaluation: Evaluation
    proximity: tuple
    last_price: float
    state: str = "PENDING"  # PENDING | CONFIRMED | SUBMITTED | ENTERED | INVALIDATED | EXPIRED
    confirm: Snapshot | None = None
    theoretical: float | None = None
    reason: str = ""
    filters: dict = field(default_factory=dict)
    candles: int = 0  # execution candles completed since the setup candle


@codec.saved
@dataclass
class Trade:
    trade_id: str
    setup: Setup
    signal_ts: datetime
    theoretical_entry: float
    decision_price: float
    qty: int
    filters: dict
    metrics: dict
    indicators: dict
    tick_info: dict
    entry_price: float = 0.0
    entry_time: datetime | None = None
    policy: ExitPolicy | None = None
    ambiguous: bool = False
    exit_decision: str = ""
    exit_reference: float | None = None
    exit_waiting: bool = False  # virtual exit decided after the close: fills at the next open


@dataclass
class StockState:
    token: int
    phase: str = "IDLE"  # IDLE | SETUP | ENTRY_PENDING | IN_TRADE
    setup: Setup | None = None
    trade: Trade | None = None
    degraded: str = ""  # non-empty: data problem, no new setups
    last_eval: dict = field(default_factory=dict)
    last_filters: dict = field(default_factory=dict)
    last_candle: datetime | None = None  # latest completed execution candle handled


class VariantRunner:
    def __init__(self, variant: VariantConfig, params: StrategyParams, executor, db: StrategyDB | None,
                 run_mode: str, real: bool, progress: Callable[[int], StockProgress] | None = None,
                 on_real_completed: Callable[[int], None] | None = None, strategy_id: str = "MTF_ADX_PULLBACK",
                 version: str = "V1", profile: str = "scalping", timeframes: dict[str, str] | None = None,
                 overnight: bool = False):
        self.v = variant
        self.p = params
        self.rules = BuyRules(params)
        self.exec = executor
        self.db = db
        self.run_mode = run_mode
        self.real = real
        self.progress = progress
        self.on_real_completed = on_real_completed or (lambda token: None)
        self.strategy_id = strategy_id
        self.version = version
        self.profile = profile
        self.timeframes = timeframes or {}
        self.overnight = overnight
        execution = Timeframe(self.timeframes.get("EXECUTION", "2m"))
        self.execution_delta = execution.timedelta
        self.daily = not execution.intraday  # daily or longer execution candles
        self._persist = overnight and db is not None and run_mode != "replay"
        self._saved: set[int] = set()
        self.stocks: dict[int, StockState] = {}
        self.closed: list[dict] = []  # journal rows produced by this runner (also persisted)
        self.mv: MarketView | None = None
        if isinstance(executor, VirtualBook):
            executor.on_closed = self._on_closed

    @property
    def db_variant(self) -> str:
        return f"{self.v.id}-REAL" if self.real else self.v.id

    def _follows(self, s: Setup, start: datetime) -> bool:
        """May the execution candle starting at ``start`` trigger the setup? By default only
        the candle right after the setup candle (``setup_valid_candles``). Daily candles are
        counted as they complete, so weekends and holidays don't use them up."""
        n = self.p.setup_valid_candles
        if self.daily:
            return start > s.candle.start and s.candles < n
        return start.date() == s.candle.start.date() and s.candle.start < start <= s.candle.start + n * self.execution_delta

    def _in_session(self, now: datetime) -> bool:
        return time.fromisoformat(self.mv.session_open) <= now.time() < SESSION_CLOSE

    @property
    def mode_label(self) -> str:
        return "REAL" if self.real else ("REPLAY" if self.run_mode == "replay" else "SHADOW")

    def st(self, token: int) -> StockState:
        return self.stocks.setdefault(token, StockState(token))

    # ==================================================================
    # Completed 2-minute candle (called once all candles closing together
    # have been applied to the indicators)
    # ==================================================================
    def on_2m_close(self, token: int, ev: Evaluation, mv: MarketView) -> None:
        self.mv = mv
        st = self.st(token)
        s2 = mv.s(token, 2)
        if not s2:
            return
        last = s2[-1]
        self._sync_pending(st, mv)
        if st.phase == "IN_TRADE" and st.trade and st.trade.policy:
            ok, cond = self.rules.extension_ok(s2[-2:])
            for a in st.trade.policy.on_candle(ok):
                self._act(st, a, last.close, mv, candle_exit=True)
        if st.phase == "SETUP" and st.setup:
            self._setup_candle_closed(st, last, ev, mv)
        if st.phase == "IDLE":
            self._maybe_new_setup(st, last, ev, mv)
        st.last_candle = last.start
        self._save(token)

    def _setup_candle_closed(self, st: StockState, c: Snapshot, ev: Evaluation, mv: MarketView) -> None:
        s = st.setup
        if c.start <= s.candle.start:
            return
        mode = self.v.entry_mode
        following = self._follows(s, c.start)
        s.candles += 1
        more = following and self._follows(s, c.start + self.execution_delta)  # can the next candle still trigger it?
        if s.state == "CONFIRMED":
            self._end_setup(st, "EXPIRED", "NO_PRICE_AFTER_CONFIRMATION")
            return
        if mode == "LIVE_BREAK":
            if more:
                self._keep_waiting(st, c)
            else:
                self._end_setup(st, "EXPIRED", self._expiry_reason)
            return
        if not following:
            self._end_setup(st, "EXPIRED", "MISSING_CONFIRMATION_CANDLE")
            return
        if not self.rules.confirmation_ok(c, s.trigger, s.candle):
            if more:
                self._keep_waiting(st, c)
            else:
                self._end_setup(st, "EXPIRED", "NO_CONFIRMATION")
            return
        s.confirm = c
        if mode == "CLOSE_CONFIRMATION":
            s.state, s.theoretical = "CONFIRMED", c.close  # enter at the next available price
        else:  # CONFIRM_AND_RETEST: passive limit at the setup open
            s.theoretical = s.trigger
            self._attempt_entry(st, mv, price=c.close, theoretical=s.trigger, limit=True)

    @property
    def _expiry_reason(self) -> str:
        return "NEXT_CANDLE_CLOSED_WITHOUT_ENTRY" if self.p.setup_valid_candles == 1 else "VALID_CANDLES_PASSED"

    def _low_hit(self, price: float, s: Setup) -> bool:
        return self.p.setup_low_invalidates and self.rules.breached(price, s.candle)

    def _keep_waiting(self, st: StockState, c: Snapshot) -> None:
        if self._low_hit(c.low, st.setup):
            self._end_setup(st, "INVALIDATED", "SETUP_LOW_BREACHED")
        else:
            st.setup.last_price = c.close

    def _maybe_new_setup(self, st: StockState, c: Snapshot, ev: Evaluation, mv: MarketView) -> None:
        if not self.rules.is_setup_candle(c):
            return
        now = mv.now()
        if st.degraded:
            self._record(st.token, c, "REJECTED", [f"DATA_{st.degraded}"], {})
            return
        if not self.daily and not (self.p.first_entry <= now.time() < self.p.last_entry):
            return  # outside the entry window: not an opportunity
        if not ev.ok:
            return  # mandatory-condition rejections are recorded once per stock by the strategy
        s15 = mv.s(st.token, 15, 2)
        controlled = "D" in self.v.filters
        prox = self.rules.proximity(c, s15[-1].adx, s15[-2].adx if len(s15) >= 2 else None, controlled)
        if not prox[0]:
            self._record(st.token, c, "REJECTED", ["SMA_PROXIMITY"],
                         {"distance": prox[1], "max": prox[2], "rule": prox[3]})
            return
        inst = mv.instrument(st.token)
        st.setup = Setup(st.token, c, self.rules.trigger_price(c), self.rules.stop_price(c, inst.tick_size), now,
                         c.start + (1 + self.p.setup_valid_candles) * self.execution_delta, ev, prox, c.close)
        st.phase = "SETUP"

    # ==================================================================
    # Live ticks
    # ==================================================================
    def on_tick(self, token: int, tick: Tick, mv: MarketView) -> None:
        self.mv = mv
        st = self.stocks.get(token)
        if st is None:
            return
        price, now = tick.ltp, mv.now()
        if self.overnight and not (self._in_session(now) and self._in_session(tick.exchange_ts)
                                   and tick.exchange_ts.date() == now.date()):
            return  # pre-open auction prices and yesterday's close are not tradable
        if st.phase == "SETUP":
            s = st.setup
            if self._outside_window(s, now):
                if self._low_hit(price, s) and s.state == "PENDING":
                    self._end_setup(st, "INVALIDATED", "SETUP_LOW_BREACHED")
                return
            if s.state == "CONFIRMED":
                self._attempt_entry(st, mv, price=price, theoretical=s.theoretical, tick=tick)
            elif s.state == "PENDING" and self.v.entry_mode == "LIVE_BREAK":
                self._live_break(st, price, now, mv, tick)
            if st.phase == "SETUP" and st.setup and st.setup.state == "PENDING":
                ok, why = mv.fresh(token)
                if not ok:
                    self._end_setup(st, "INVALIDATED", "STALE_DATA")
        elif st.phase == "ENTRY_PENDING":
            if not self.real:
                self.exec.check_limit(token, tick.ask or price, now)
                s = st.setup
                if st.phase == "ENTRY_PENDING" and s and self.rules.breached(price, s.candle):
                    self.exec.cancel_entry(token)
            self._sync_pending(st, mv)
        if st.phase == "IN_TRADE":
            if st.trade.exit_waiting:
                self._exit_at_open(st, price, now, bid=tick.bid)
            else:
                self._manage(st, price, price, now, mv, bid=tick.bid)

    def _outside_window(self, s: Setup, now: datetime) -> bool:
        """A daily setup already exists at the open, before entries are allowed. One that is
        still valid on a later day also outlives the end of today's window."""
        if not self.daily:
            return False
        return now.time() < self.p.first_entry or (
            now.time() >= self.p.last_entry and s.candles + 1 < self.p.setup_valid_candles)

    def _live_break(self, st: StockState, price: float, now: datetime, mv: MarketView, tick: Tick) -> None:
        s = st.setup
        if not self.daily and (now >= s.expires or now.date() != s.candle.start.date()):
            self._end_setup(st, "EXPIRED", self._expiry_reason)
            return
        if self._low_hit(price, s):
            self._end_setup(st, "INVALIDATED", "SETUP_LOW_BREACHED")
            return
        crossed = self.rules.crossed(s.last_price, price, s.trigger)
        s.last_price = price
        if not crossed:
            return
        f2 = mv.forming2(st.token)
        if f2 is None or not self._follows(s, f2.start):
            return
        if self.daily and self._low_hit(f2.low, s):  # earlier today, while the app was off
            self._end_setup(st, "INVALIDATED", "SETUP_LOW_BREACHED")
            return
        if not self.rules.candle_in_direction(f2.open, price):
            return  # crossing while the trigger candle is red: keep watching
        self._attempt_entry(st, mv, price=price, theoretical=s.trigger, tick=tick)

    # ==================================================================
    # Entry decision (shared by all entry modes and by replay)
    # ==================================================================
    def _attempt_entry(self, st: StockState, mv: MarketView, price: float, theoretical: float,
                       tick: Tick | None = None, limit: bool = False) -> bool:
        s = st.setup
        token = st.token
        now = mv.now()
        inst = mv.instrument(token)
        reasons: list[str] = []
        if not (self.p.first_entry <= now.time() < self.p.last_entry):
            reasons.append("ENTRY_WINDOW_ENDED")
        ok, why = mv.fresh(token)
        if not ok:
            reasons.append("STALE_DATA")
        existing = self.exec.state(token)
        if existing is not None:
            reasons.append("POSITION_EXISTS")
        qty = 1
        if self.real:
            prog = self.progress(token)
            allowed, why = prog.real_entries_allowed
            if not allowed:
                reasons.append(why)
            qty = min(prog.quantity, self.p.max_test_quantity)
        else:
            qty = min(self.p.default_quantity, self.p.max_test_quantity)
        s2, s5, s15 = mv.s(token, 2), mv.s(token, 5), mv.s(token, 15)
        ev = self.rules.mandatory(s2[-2:], s5[-2:], s15[-2:])
        if not ev.ok:
            reasons.append("TREND_CONDITIONS_INVALID:" + ",".join(ev.failed))
        risk = (price - s.stop) * self.rules.sign
        if risk <= 0:
            reasons.append("INVALID_RISK")
        allowed_slip = min(self.p.max_entry_slippage_ticks * inst.tick_size,
                           self.p.max_entry_slippage_r * max(risk, 0.0))
        if not limit and (price - theoretical) * self.rules.sign > allowed_slip + 1e-9:
            reasons.append("ENTRY_TOO_EXTENDED")
        fc = FilterContext(self.rules, self.p, inst, qty, s.candle, s.trigger, s.stop, price, s2, s5, s15, now,
                           mv.forming2(token), tick or mv.last_tick(token), mv.charges, mv.session_open)
        results = evaluate_all(fc)
        s.filters = {k: {"passed": r.passed, **r.detail} for k, r in results.items()}
        st.last_filters = {k: r.passed for k, r in results.items()}
        for code in self.v.filters:
            if not results[code].passed:
                reasons.append(f"FILTER_{code}")
        details = {"price": price, "theoretical": theoretical, "filters": s.filters, "evaluation": ev.values}
        if reasons:
            self._end_setup(st, "REJECTED", ",".join(reasons), details)
            return False
        t = tick or mv.last_tick(token)
        req = EntryRequest(token, inst, Side.BUY, qty, s.stop, self._cap_r(), theoretical, price,
                           s.candle.start, now,
                           limit_price=s.trigger if limit else None,
                           max_price=None if limit else round_to_tick(
                               theoretical + self.rules.sign * allowed_slip, inst.tick_size,
                               Side.SELL if self.rules.sign > 0 else Side.BUY),  # never beyond the allowance
                           timeout_s=self.p.retest_expiry_s if limit else None,
                           bid=t.bid if t else None, ask=t.ask if t else None)
        accepted, why = self.exec.submit(req)
        if not accepted:
            code = why.replace(BLOCKED, "SESSION_NOT_ALLOWED").replace(" ", "") if why.startswith(BLOCKED) \
                else f"RISK_OR_EXECUTION:{why}"
            self._end_setup(st, "REJECTED", code, details)
            return False
        trade = Trade(f"{self.v.id}-{self.mode_label[0]}-{token}-{s.candle.start:%Y%m%d%H%M}-{next(_ids)}", s, now,
                      theoretical, price, qty, s.filters, setup_metrics(fc),
                      self._indicator_snapshot(mv, token), self._tick_info(t))
        st.trade = trade
        s.state = "SUBMITTED"
        st.phase = "ENTRY_PENDING"
        self._save(token)
        self._record(token, s.candle, "ENTERED", [], details)
        self._sync_pending(st, mv)
        return True

    def _cap_r(self) -> int:
        return {"FIXED_3R": 3, "FIXED_4R": 4}.get(self.v.exit_mode, 5)

    def _sync_pending(self, st: StockState, mv: MarketView) -> None:
        """ENTRY_PENDING -> IN_TRADE once the entry is (fully) filled."""
        if st.phase != "ENTRY_PENDING" or st.trade is None:
            return
        es: ExecState | None = self.exec.state(st.token)
        if es is None or es.status not in ("OPEN", "EXITING"):
            return
        tr = st.trade
        tr.entry_price, tr.entry_time, tr.qty = es.entry_price, es.entry_time or mv.now(), es.qty or tr.qty
        st.setup.state = "ENTERED"
        st.phase = "IN_TRADE"
        inst = mv.instrument(st.token)
        try:
            tr.policy = ExitPolicy(self.v.exit_mode, tr.entry_price, st.setup.stop, self.rules.sign,
                                   inst.tick_size, tr.entry_time)
        except ValueError as exc:
            log.warning("%s %s: %s", self.v.id, st.token, exc)
            tr.exit_decision = "INVALID_RISK"
            if self.real:
                self.exec.exit(st.token, "INVALID_RISK")
            else:
                t = mv.last_tick(st.token)
                self.exec.exit(st.token, "INVALID_RISK", t.ltp if t else es.entry_price, now=mv.now())
            return
        self._save(st.token)

    # ==================================================================
    # Trade management
    # ==================================================================
    def _manage(self, st: StockState, high: float, low: float, now: datetime, mv: MarketView,
                bid: float | None = None, bar_open: float | None = None) -> None:
        """Tick mode: high == low == LTP. Bar mode (replay): ``bar_open`` is set."""
        tr = st.trade
        if tr is None or tr.policy is None:
            return
        pol = tr.policy
        bar = bar_open is not None
        if not self.real:  # shadow stops are simulated here; real stops rest at the broker
            adverse = low if bid is None else min(low, bid)
            if (adverse - pol.stop) * self.rules.sign <= 0:
                if bar:
                    fill = min(pol.stop, bar_open)  # gap through the stop fills at the open
                    if (high - pol.level(pol.cap_r)) * self.rules.sign >= 0:
                        tr.ambiguous = True  # stop and target in one bar: assume the stop
                    pol.ex.update(high, low, now)
                else:
                    fill = adverse
                    pol.ex.update(adverse, adverse, now)
                self._exit(st, pol.stop_reason(), fill, now)
                return

        def ext_check():
            return self.rules.extension_ok(mv.s(st.token, 2, 2))

        for a in pol.on_price(high, low, now, ext_check):
            if a.kind == "EXIT":
                px = a.level if (bar and a.level is not None) else (bid if bid else high)
                self._exit(st, a.reason, px, now)
            else:
                self._act(st, a, high, mv)
            if st.phase != "IN_TRADE" or st.trade is None or st.trade.exit_decision:
                break

    def _act(self, st: StockState, a, price: float, mv: MarketView, candle_exit: bool = False) -> None:
        if a.kind == "MOVE_STOP":
            self.exec.move_stop(st.token, a.level, a.reason)
            self._save(st.token)
        elif a.kind == "EXIT":
            t = mv.last_tick(st.token)
            self._exit(st, a.reason, price, mv.now(), bid=None if candle_exit else (t.bid if t else None))

    def _exit(self, st: StockState, reason: str, price: float, now: datetime, bid: float | None = None) -> None:
        tr = st.trade
        if tr.exit_decision:
            return  # already exiting
        tr.exit_decision = reason
        tr.exit_reference = price
        if self.real:
            self._save(st.token)
            self.exec.exit(st.token, reason)  # after the close, the engine sends it at the next open
        elif self.overnight and not self._in_session(now):
            tr.exit_waiting = True
            self._save(st.token)
        else:
            self.exec.exit(st.token, reason, price, now=now, bid=bid)

    def _exit_at_open(self, st: StockState, price: float, now: datetime, bid: float | None = None) -> None:
        st.trade.exit_waiting = False
        self.exec.exit(st.token, st.trade.exit_decision, price, now=now, bid=bid)

    # ==================================================================
    # Close / bookkeeping
    # ==================================================================
    def on_real_closed(self, token: int, net: float, reason: str, rec) -> None:
        st = self.stocks.get(token)
        if st is None or st.trade is None:
            return
        if rec is None:
            info = ClosedInfo(False, reason="ENTRY_NOT_FILLED")
        else:
            info = ClosedInfo(True, rec.qty, rec.entry_price, rec.exit_price, rec.entry_time, rec.exit_time,
                              rec.gross_pnl, rec.charges, rec.net_pnl, reason,
                              rec.meta.get("exit_reference"), rec.meta.get("latency", {}),
                              rec.meta.get("stop_history", []), rec.meta.get("final_stop"))
            info.exit_slippage = rec.meta.get("exit_slippage")
        self._on_closed(token, info)

    def _on_closed(self, token: int, info: ClosedInfo) -> None:
        st = self.st(token)
        tr = st.trade
        st.phase, st.trade = "IDLE", None
        self._save(token)
        if st.setup is not None and st.setup.state != "ENTERED":
            st.setup.state = "EXPIRED"
        if tr is None:
            return
        if not info.filled:
            self._record(token, tr.setup.candle, "NOT_FILLED", [info.reason], {})
            return
        if tr.policy is None:  # closed before we built the policy (e.g. instant stop)
            try:
                tr.policy = ExitPolicy(self.v.exit_mode, info.entry_price, tr.setup.stop, self.rules.sign,
                                       0.05, info.entry_time or tr.signal_ts)
            except ValueError:
                tr.policy = None
        row = self._journal_row(tr, info)
        self.closed.append(row)
        if self.db is not None:
            self.db.journal_trade(row)
        if self.real:
            self.on_real_completed(token)

    def _exit_code(self, tr: Trade, info: ClosedInfo) -> str:
        r = info.reason or ""
        if tr.exit_decision and (r.startswith("STRATEGY:") or not self.real):
            return tr.exit_decision
        if r.startswith("SQUAREOFF"):
            return "KILL_SWITCH" if "kill switch" in r else "SQUARE_OFF"
        if r in ("STOP", "STOP_LOSS"):
            return tr.policy.stop_reason() if tr.policy else "STOP_LOSS"
        if r == "TARGET":
            return f"TARGET_{self._cap_r()}R"
        if r.startswith("STRATEGY:"):
            return r.split(":", 1)[1]
        return r or "UNKNOWN"

    def _journal_row(self, tr: Trade, info: ClosedInfo) -> dict:
        pol = tr.policy
        risk = pol.risk if pol else None
        qty = info.qty or tr.qty
        if pol is not None:
            pol.ex.update(info.exit_price, info.exit_price, info.exit_time or tr.signal_ts)
        gross_r = (info.exit_price - info.entry_price) * self.rules.sign / risk if risk else None
        net_r = info.net / (risk * qty) if risk and qty else None
        ms = pol.ex.milestones if pol else {}
        exit_time = info.exit_time or self.mv.now() if self.mv else info.exit_time
        exit_code = self._exit_code(tr, info)
        exit_slip = getattr(info, "exit_slippage", None)
        if exit_slip is None and tr.exit_reference is not None:
            exit_slip = round((tr.exit_reference - info.exit_price) * self.rules.sign, 4)
        s = tr.setup
        return {
            "trade_id": tr.trade_id, "strategy_id": self.strategy_id, "strategy_version": self.version,
            "variant": self.v.id, "mode": self.mode_label, "run_mode": self.run_mode,
            "profile": self.profile, "direction": "BUY",
            "timeframes": json.dumps(self.timeframes, sort_keys=True),
            "token": s.token, "symbol": self.mv.instrument(s.token).tradingsymbol if self.mv else str(s.token),
            "trading_date": tr.signal_ts.date().isoformat(), "signal_ts": tr.signal_ts.isoformat(),
            "entry_ts": info.entry_time.isoformat() if info.entry_time else None,
            "exit_ts": exit_time.isoformat() if exit_time else None,
            "entry_mode": self.v.entry_mode, "exit_mode": self.v.exit_mode, "qty": qty,
            "theoretical_entry": tr.theoretical_entry, "entry_price": info.entry_price, "exit_price": info.exit_price,
            "initial_stop": s.stop, "final_stop": pol.stop if (pol and not self.real) else (info.final_stop or (pol.stop if pol else None)),
            "initial_risk": round(risk, 4) if risk else None,
            "gross_pnl": round(info.gross, 4), "charges": round(info.charges, 4), "net_pnl": round(info.net, 4),
            "gross_r": round(gross_r, 4) if gross_r is not None else None,
            "net_r": round(net_r, 4) if net_r is not None else None,
            "mfe_r": round(pol.ex.mfe_r, 4) if pol else None, "mae_r": round(pol.ex.mae_r, 4) if pol else None,
            "exit_reason": exit_code,
            "duration_s": (exit_time - info.entry_time).total_seconds() if (exit_time and info.entry_time) else None,
            **{f"reached_{n}r": int(n in ms) for n in (1, 2, 3, 4, 5)},
            "entry_slippage": round((info.entry_price - tr.theoretical_entry) * self.rules.sign, 4),
            "exit_slippage": exit_slip, "ambiguous": int(tr.ambiguous),
            "details": {
                "setup_candle": {**s.candle.as_dict(), "range": s.candle.range, "body": s.candle.body},
                "trigger_candle": tr.tick_info.get("forming2"),
                "confirm_candle": s.confirm.as_dict() if s.confirm else None,
                "indicators": tr.indicators, "mandatory": s.evaluation.conditions, "proximity": list(s.proximity),
                "filters": tr.filters, "metrics": tr.metrics, "tick": tr.tick_info,
                "targets": {f"{n}R": pol.level(n) for n in (1, 2, 3, 4, 5)} if pol else {},
                "mfe_price": pol.ex.mfe_price if pol else None, "mae_price": pol.ex.mae_price if pol else None,
                "milestone_seconds": ms, "stop_history": (pol.stop_history if pol else []) + list(info.stop_history or []),
                "latency": info.latency, "extension_at_3r": getattr(pol, "extension_at_3r", None),
                "decision_price": tr.decision_price, "broker_exit_reason": info.reason,
                "hypothetical": not self.real,
                "profile": self.profile,
                "timeframes": self.timeframes,
                "entry_rules": entry_rules(self.p),
            },
        }

    def _end_setup(self, st: StockState, outcome: str, reason: str, details: dict | None = None) -> None:
        s = st.setup
        if s is None:
            return
        s.state, s.reason = outcome, reason
        self._record(st.token, s.candle, outcome, reason.split(","), details or {})
        if st.phase == "SETUP":
            st.phase = "IDLE"
        st.setup = None if st.phase == "IDLE" else st.setup
        self._save(st.token)

    def _record(self, token: int, candle: Snapshot, outcome: str, reasons: list[str], details: dict) -> None:
        if self.db is not None:
            sym = self.mv.instrument(token).tradingsymbol if self.mv else str(token)
            self.db.record_setup(self.db_variant, token, sym, candle.start, outcome, reasons, details, self.profile)

    def _indicator_snapshot(self, mv: MarketView, token: int) -> dict:
        out = {}
        for tf in (2, 5, 15):
            last = mv.s(token, tf, 2)
            out[f"{tf}m"] = [x.as_dict() for x in last]
        return out

    @staticmethod
    def _tick_info(t: Tick | None) -> dict:
        if t is None:
            return {}
        return {"ltp": t.ltp, "bid": t.bid, "ask": t.ask, "bid_qty": t.bid_qty, "ask_qty": t.ask_qty,
                "spread": (t.ask - t.bid) if (t.ask and t.bid) else None}

    # ==================================================================
    # Saved state (overnight profiles)
    # ==================================================================
    def _save(self, token: int) -> None:
        if not self._persist:
            return
        st = self.st(token)
        if st.phase == "IDLE" or (st.phase == "SETUP" and not self.daily):
            if token in self._saved:
                self._saved.discard(token)
                self.db.save_open(self.profile, self.db_variant, token, None)
            return
        self._saved.add(token)
        self.db.save_open(self.profile, self.db_variant, token, codec.dumps({
            "phase": st.phase, "setup": None if st.trade else st.setup, "trade": st.trade,
            "virtual": None if self.real else self.exec.pos.get(token), "last_candle": st.last_candle}))

    def restore(self, token: int, text: str, mv: MarketView) -> bool:
        """Continue what an earlier run left open. False: it is no longer open, and
        the saved state is removed."""
        self.mv = mv
        s = codec.loads(text)
        self._saved.add(token)
        if s["phase"] != "SETUP" and (self.exec.state(token) is None if self.real else s["virtual"] is None):
            self._save(token)  # still IDLE
            return False
        st = self.st(token)
        st.phase, st.trade, st.last_candle = s["phase"], s["trade"], s["last_candle"]
        st.setup = st.trade.setup if st.trade else s["setup"]
        if s["virtual"] is not None:
            self.exec.pos[token] = s["virtual"]
        return True

    def catch_up(self, token: int, ev: Evaluation, mv: MarketView) -> None:
        """Daily or longer execution candles close when the app may be off. At startup,
        handle the last completed one as if it had just closed, once."""
        st = self.st(token)
        candles = mv.s(token, 2)
        if not candles or (st.last_candle and candles[-1].start <= st.last_candle):
            return
        last = candles[-1]
        self.mv = mv
        if st.phase == "SETUP" and st.setup:
            handled = st.last_candle or st.setup.candle.start
            if sum(c.start > handled for c in candles) > 1:
                self._end_setup(st, "EXPIRED", "MISSED_CANDLES")
        if st.phase == "IDLE" and self.db and self.db.setup_used(self.profile, self.db_variant, token, last.start):
            st.last_candle = last.start
            return
        self.on_2m_close(token, ev, mv)

    # ==================================================================
    # Data problems / session end
    # ==================================================================
    def invalidate(self, token: int, reason: str) -> None:
        st = self.stocks.get(token)
        if st and st.phase == "SETUP":
            self._end_setup(st, "INVALIDATED", reason)

    def close_token(self, token: int, now: datetime, reason: str) -> None:
        st = self.stocks.get(token)
        if st is None or self.real:
            return
        if st.phase == "SETUP":
            self._end_setup(st, "EXPIRED", reason)
        elif st.phase == "ENTRY_PENDING":
            self.exec.cancel_entry(token)
        elif st.phase == "IN_TRADE" and st.trade and not st.trade.exit_decision:
            t = self.mv.last_tick(token) if self.mv else None
            st.trade.exit_decision = reason
            self.exec.exit(token, reason, t.ltp if t else st.trade.entry_price, now=now, bid=t.bid if t else None)

    def flatten(self, now: datetime, reason: str = "SQUARE_OFF") -> None:
        """Shadow square-off (real positions are squared off by the risk engine)."""
        if self.real:
            for st in self.stocks.values():
                if st.phase == "SETUP":
                    self._end_setup(st, "EXPIRED", "SESSION_END")
            return
        for st in list(self.stocks.values()):
            if st.phase == "SETUP":
                self._end_setup(st, "EXPIRED", "SESSION_END")
            else:
                self.close_token(st.token, now, reason)

    # ==================================================================
    # Replay: one bar (OHLC only, intrabar order unknown)
    # ==================================================================
    def on_bar(self, token: int, bar: Candle, prev_close: float, mv: MarketView) -> None:
        """Conservative bar evaluation. Never invents an intrabar path:
        - a setup whose low is breached in the same bar as the trigger crossing
          is discarded as AMBIGUOUS_BAR;
        - entries fill at the trigger (or the bar open if it gapped through);
        - no target is credited in the entry bar;
        - if stop and target are both inside one bar, the stop is assumed and
          the trade is flagged ambiguous;
        - stop moves apply from the next bar."""
        self.mv = mv
        st = self.stocks.get(token)
        if st is None:
            return
        now = mv.now()
        if st.phase == "SETUP":
            s = st.setup
            waiting = self._outside_window(s, now)
            if s.state == "CONFIRMED":
                if not waiting and self._attempt_entry(st, mv, price=bar.open, theoretical=s.theoretical):
                    self._sync_pending(st, mv)
                return
            if self.v.entry_mode != "LIVE_BREAK" or s.state != "PENDING":
                return
            f2 = mv.forming2(token)
            if f2 is None or not self._follows(s, f2.start):
                return
            if self.daily:  # as live: what traded before the entry window is not a crossing
                prev_close = s.last_price
            breach = self._low_hit(bar.low, s)
            # A crossing needs the previous price at/below the trigger; if the
            # price was already above it, the intrabar path is unknown: no entry.
            cross = not waiting and prev_close <= s.trigger and bar.high > s.trigger
            if breach and cross:
                self._end_setup(st, "INVALIDATED", "AMBIGUOUS_BAR")
                return
            if breach:
                self._end_setup(st, "INVALIDATED", "SETUP_LOW_BREACHED")
                return
            if not waiting:
                s.last_price = bar.close
            if cross:
                fill = bar.open if bar.open > s.trigger else s.trigger
                if not self.rules.candle_in_direction(f2.open, fill):
                    return
                if self._attempt_entry(st, mv, price=fill, theoretical=s.trigger) and st.phase == "ENTRY_PENDING":
                    self._sync_pending(st, mv)
                # Only possible with setup_low_invalidates off: the order inside the bar is
                # unknown, so assume the stop was hit after the entry.
                if st.phase == "IN_TRADE" and st.trade.policy and bar.low <= st.trade.policy.stop:
                    st.trade.ambiguous = True
                    self._exit(st, "STOP_LOSS", st.trade.policy.stop, now)
            return
        if st.phase == "ENTRY_PENDING":
            s = st.setup
            self.exec.check_limit(token, float("inf"), now)  # an expired limit can't fill in this bar
            if st.phase != "ENTRY_PENDING":
                return
            if bar.low <= s.trigger:
                self.exec.fill_at(token, min(s.trigger, bar.open), now, add_slippage=False)
                self._sync_pending(st, mv)
                if st.phase == "IN_TRADE" and bar.low <= st.trade.policy.stop:
                    st.trade.ambiguous = True
                    self._exit(st, "STOP_LOSS", st.trade.policy.stop, now)
            else:
                self.exec.check_limit(token, bar.low, now)
            return
        if st.phase == "IN_TRADE" and st.trade.exit_waiting:
            self._exit_at_open(st, bar.open, now)
        elif st.phase == "IN_TRADE" and not st.trade.exit_decision:
            self._manage(st, bar.high, bar.low, now, mv, bar_open=bar.open)
