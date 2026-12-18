"""MTF_ADX_PULLBACK_V1 plugged into the platform's Strategy interface.

Runs one REAL variant (V0 baseline, orders through the execution engine, which
is the paper broker unless live trading is explicitly authorised) and any
number of SHADOW variants (virtual fills only) on the same market data.

The candles come from the trading profile: every instance runs one profile.
"""

from __future__ import annotations

import logging
from datetime import datetime, time
from pathlib import Path

from ...clock import at
from ...config import ChargesConfig
from ...indicators import IndicatorSeries, Snapshot
from ...market_sessions import NO_GATE
from ...models import Candle, Instrument, Tick
from ...timeframes import DAY_MIN, ROLE_NAMES
from ...strategy.base import Strategy, StrategyContext
from . import STRATEGY_ID, STRATEGY_VERSION
from .conditions import BuyRules
from .core import VariantRunner
from .executors import RealExecutor, VirtualBook
from .params import REAL_VARIANT, parse_params, parse_variants, with_profile_window
from ...journal import StockProgress, StrategyDB

log = logging.getLogger("algotrade.strategy.mtf_adx")


class _View:
    """MarketView for the runners: completed-candle indicators + live data."""

    def __init__(self, strat: "MtfAdxPullbackStrategy", ctx: StrategyContext):
        self.strat = strat
        self.ctx = ctx
        self.session_open = strat.runtime.get("session_open", "09:15")
        self.charges: ChargesConfig = strat.runtime.get("charges") or ChargesConfig()

    def s(self, token: int, tf: int, k: int | None = None) -> list[Snapshot]:
        actual = self.strat.role_minutes(tf)
        ser = self.strat.series[token].get(actual)
        if ser is None:
            return []
        return list(ser.snapshots) if k is None else ser.last(k)

    def forming2(self, token: int) -> Candle | None:
        return self.ctx.forming(token, self.strat.execution_minutes)

    def instrument(self, token: int) -> Instrument:
        return self.ctx.instrument(token)

    def now(self) -> datetime:
        return self.ctx.now()

    def fresh(self, token: int) -> tuple[bool, str]:
        return self.ctx.data_fresh(token)

    def last_tick(self, token: int) -> Tick | None:
        return self.ctx.last_tick(token)


LEGACY_ROLES = {2: "EXECUTION", 5: "PULLBACK", 15: "TREND"}


class MtfAdxPullbackStrategy(Strategy):
    roles = ROLE_NAMES
    version = STRATEGY_VERSION
    journal_id = STRATEGY_ID
    own_journal = True
    # one watchlist, journal and trade quota per stock, whatever the profile
    shared_params = ("watchlist", "shadow_variants", "db_path", "default_quantity", "max_test_quantity",
                     "trade_limit", "approve_increment")
    tick_based = True

    def __init__(self, name, tokens, params=None, windows=None):
        raw = dict(params or {})
        selection = {k: raw.pop(k) for k in ("profile", "timeframe") if k in raw}
        self.watchlist_cfg = {w["symbol"]: w for w in raw.pop("watchlist", [])}
        variants_raw = raw.pop("shadow_variants", None)
        self.db_path = raw.pop("db_path", None)
        super().__init__(name, tokens, selection, windows)
        self.p = parse_params(with_profile_window(raw, self.profile))
        self.rules = BuyRules(self.p)
        self.shadow_cfg = parse_variants(variants_raw) if self.p.shadow_enabled else []
        self.runtime: dict = {}
        self.series: dict[int, dict[int, IndicatorSeries]] = {}
        self.runners: list[VariantRunner] = []
        self.real: VariantRunner | None = None
        self.progress: dict[int, StockProgress] = {}
        self.db: StrategyDB | None = None
        self.degraded: dict[int, str] = {}
        self._dirty: set[int] = set()
        self._flattened_day: str | None = None
        self._rejections_today: tuple[str, int] = ("", 0)
        self.view: _View | None = None

    def role_minutes(self, legacy_role_tf: int) -> int:
        return self.minutes(LEGACY_ROLES[legacy_role_tf])

    @property
    def execution_minutes(self) -> int:
        return self.minutes("EXECUTION")

    @property
    def daily(self) -> bool:
        """Daily or longer execution candles: they close after the market does."""
        return self.execution_minutes >= DAY_MIN

    @classmethod
    def history_candles(cls, params: dict) -> dict[str, int]:
        ip = parse_params({"indicators": params.get("indicators", {})}).indicators
        return {"TREND": ip.min_candles_15m, "PULLBACK": ip.min_candles_5m,
                "EXECUTION": max(ip.min_candles_2m, ip.sma_slow)}

    # ------------------------------------------------------------------ setup
    def configure_runtime(self, runtime: dict) -> None:
        self.runtime = runtime

    def _new_series(self, tf: int) -> IndicatorSeries:
        ip = self.p.indicators
        return IndicatorSeries(tf, ip.dmi_period, ip.sma_fast, ip.sma_slow, ip.volume_period,
                               history=max(400, ip.sma_slow + 50))

    def _rebuild(self, ctx: StrategyContext, token: int) -> None:
        self.series[token] = {}
        for tf in self.timeframes:
            ser = self._new_series(tf)
            for c in ctx.candles(token, tf):
                ser.update(c)
            self.series[token][tf] = ser

    def on_start(self, ctx: StrategyContext) -> None:
        run_mode = self.runtime.get("run_mode", "paper")
        if run_mode == "live" and not self.profile.live_enabled:
            raise ValueError(f"profile {self.profile.name} live execution is disabled")
        path = self.db_path or str(Path(self.runtime.get("data_dir", "./data")) / "strategy.sqlite")
        gate = self.runtime.get("entry_gate") or NO_GATE  # real entries are checked by the execution engine
        self.db = StrategyDB(path, run_mode, gate.sessions)
        self.view = _View(self, ctx)
        for tok in self.tokens:
            self._rebuild(ctx, tok)
        # One progress record per stock, shared by every profile instance on this
        # database: otherwise each would count and save trades on its own copy.
        self.progress = self.runtime.get("shared", {}).setdefault(("mtf_adx_progress", path), self.db.load_stocks())
        for tok in self.tokens:
            self._ensure_progress(ctx, tok)
        role_timeframes = {role: str(tf) for role, tf in self.role_timeframes.items()}
        profile_name = self.profile.name
        self.real = VariantRunner(REAL_VARIANT, self.p, RealExecutor(ctx), self.db, run_mode, real=True,
                                  progress=lambda t: self.progress[t], on_real_completed=self._completed,
                                  strategy_id=STRATEGY_ID, version=STRATEGY_VERSION,
                                  profile=profile_name, timeframes=role_timeframes, overnight=self.overnight)
        self.runners = [self.real]
        for v in self.shadow_cfg:
            book = VirtualBook(self.view.charges, self.p.virtual_slippage_ticks, on_closed=lambda t, i: None,
                               gate=gate)
            self.runners.append(VariantRunner(v, self.p, book, self.db, run_mode, real=False,
                                              strategy_id=STRATEGY_ID, version=STRATEGY_VERSION,
                                              profile=profile_name, timeframes=role_timeframes,
                                              overnight=self.overnight))
        if self.overnight:
            self._resume()
        not_ready = [ctx.instrument(t).tradingsymbol for t in self.tokens if not self.ready(t)]
        if not_ready:
            log.warning("indicators not warmed up yet for %s (signals wait until they are)", not_ready)

    def _resume(self) -> None:
        """Continue setups and trades saved by an earlier run."""
        runners = {r.db_variant: r for r in self.runners}
        for (variant, token), text in self.db.load_open(self.profile.name).items():
            runner = runners.get(variant)
            if runner is None or token not in self.series:
                log.warning("%s: saved %s state of %s is not used: the variant or stock is not configured now",
                            self.name, variant, token)
                if variant != self.real.db_variant:  # a real position is still open in the engine
                    self.db.save_open(self.profile.name, variant, token, None)
                continue
            try:
                kept = runner.restore(token, text, self.view)
            except (ValueError, KeyError, TypeError):
                log.exception("%s: saved %s state of %s is unreadable", self.name, variant, token)
                continue
            log.info("%s: %s %s %s", self.name, variant, self.view.instrument(token).tradingsymbol,
                     "resumed" if kept else "closed since the last run")
        if self.daily:
            for token in self.tokens:
                self._catch_up(token)

    def _catch_up(self, token: int) -> None:
        if self.ready(token):
            ev = self._evaluate(token)
            for r in self.runners:
                r.catch_up(token, ev, self.view)

    def _evaluate(self, token: int):
        s = self.view.s
        return self.rules.mandatory(s(token, 2, 2), s(token, 5, 2), s(token, 15, 2))

    def _ensure_progress(self, ctx: StrategyContext, token: int) -> StockProgress:
        if token in self.progress:
            return self.progress[token]
        inst = ctx.instrument(token)
        cfg = self.watchlist_cfg.get(f"{inst.exchange}:{inst.tradingsymbol}", {})
        live = self.runtime.get("run_mode") == "live"
        prog = StockProgress(token, inst.tradingsymbol, inst.exchange,
                             enabled=bool(cfg.get("enabled", False)) and not live,  # live: always opt-in later
                             quantity=min(int(cfg.get("quantity", self.p.default_quantity)), self.p.max_test_quantity),
                             trade_limit=self.p.trade_limit,
                             strategy_version=f"{STRATEGY_ID}_{STRATEGY_VERSION}")
        self.progress[token] = prog
        self.db.save_stock(prog)
        return prog

    def add_token(self, ctx: StrategyContext, token: int) -> None:
        if token not in self.tokens:
            self.tokens.append(token)
        self._rebuild(ctx, token)
        self._ensure_progress(ctx, token)

    def remove_token(self, ctx: StrategyContext, token: int) -> None:
        if ctx.position(token) is not None:
            raise ValueError("close the open position before removing the stock")
        if token in self.tokens:
            self.tokens.remove(token)
        for r in self.runners:
            r.close_token(token, ctx.now(), "REMOVED_FROM_WATCHLIST")
            r.invalidate(token, "REMOVED_FROM_WATCHLIST")
        self.series.pop(token, None)

    def ready(self, token: int) -> bool:
        ip = self.p.indicators
        need = {
            self.role_minutes(2): ip.min_candles_2m,
            self.role_minutes(5): ip.min_candles_5m,
            self.role_minutes(15): ip.min_candles_15m,
        }
        ser = self.series.get(token)
        if not ser:
            return False
        for tf, n in need.items():
            if tf not in ser:
                return False
            last = ser[tf].latest
            if ser[tf].count < n or last is None or last.adx is None:
                return False
        execution = ser.get(self.execution_minutes)
        return execution is not None and execution.latest is not None and execution.latest.sma200 is not None

    # ---------------------------------------------------------------- events
    def on_candle(self, ctx: StrategyContext, candle: Candle):
        ser = self.series.get(candle.token, {}).get(candle.timeframe)
        if ser is not None and ser.update(candle) is not None and candle.timeframe == self.execution_minutes:
            self._dirty.add(candle.token)
        return None

    def on_batch_end(self, ctx: StrategyContext) -> None:
        now = ctx.now()
        dirty, self._dirty = self._dirty, set()
        for token in sorted(dirty):
            if not self.ready(token):
                continue
            ev = self._evaluate(token)
            for r in self.runners:
                r.stocks.setdefault(token, r.st(token)).degraded = self.degraded.get(token, "")
                r.st(token).last_eval = {"ok": ev.ok, "conditions": ev.conditions, "values": ev.values}
                r.on_2m_close(token, ev, self.view)
            last = self.series[token][self.execution_minutes].latest
            if last.bearish and not ev.ok and (self.daily or self.p.first_entry <= now.time() < self.p.last_entry):
                self._log_rejection(token, last, ev)
        self._session_end(now)

    def on_tick(self, ctx: StrategyContext, tick: Tick):
        if tick.token not in self.series:
            return None
        for r in self.runners:
            r.on_tick(tick.token, tick, self.view)
        self._session_end(ctx.now())
        return None

    def _session_end(self, now: datetime) -> None:
        if self.overnight:
            return
        sq = self.runtime.get("square_off", time(15, 10))
        day = now.date().isoformat()
        if now.time() >= sq and self._flattened_day != day:
            self._flattened_day = day
            for r in self.runners:
                r.flatten(now, "SQUARE_OFF")

    def on_position_closed(self, ctx, token, net_pnl, reason, record=None) -> None:
        if self.real:
            self.real.on_real_closed(token, net_pnl, reason, record)

    def on_data_gap(self, ctx, token, timeframe, missing) -> None:
        self.degraded[token] = "GAP"
        for r in self.runners:
            r.invalidate(token, "DATA_GAP")
            r.st(token).degraded = "GAP"

    def on_backfill(self, ctx, token) -> None:
        self._rebuild(ctx, token)
        self.degraded.pop(token, None)
        for r in self.runners:
            r.st(token).degraded = ""

    def _completed(self, token: int) -> None:
        p = self.progress[token]
        p.completed += 1
        if p.completed >= p.trade_limit:
            p.status = "REVIEW_PENDING"
        elif p.status == "NOT_STARTED":
            p.status = "TESTING"
        self.db.save_stock(p)

    def _log_rejection(self, token: int, c: Snapshot, ev) -> None:
        day = c.start.date().isoformat()
        d, n = self._rejections_today
        n = n + 1 if d == day else 1
        self._rejections_today = (day, n)
        if n <= self.p.max_rejection_log_per_day:
            self.db.record_setup("ALL", token, self.view.instrument(token).tradingsymbol, c.start, "REJECTED",
                                 ev.failed, {"values": ev.values}, self.profile.name)

    # ------------------------------------------------------------- dashboard
    def on_command(self, ctx, command: str, args: dict):
        token = int(args["token"])
        if token not in self.progress:
            raise ValueError(f"unknown stock {token}")
        p = self.progress[token]
        if command == "enable":
            p.enabled = True
            p.status = ("REVIEW_PENDING" if p.completed >= p.trade_limit
                        else "TESTING" if p.completed else "NOT_STARTED")
        elif command == "disable":
            p.enabled = False
            p.status = "DISABLED"
        elif command == "approve":
            if p.status != "REVIEW_PENDING":
                raise ValueError("only a stock in REVIEW_PENDING can be approved")
            p.trade_limit += self.p.approve_increment
            p.status = "APPROVED"
        elif command == "set_quantity":
            q = int(args["quantity"])
            if not 1 <= q <= self.p.max_test_quantity:
                raise ValueError(f"quantity must be between 1 and {self.p.max_test_quantity} during testing")
            p.quantity = q
        else:
            raise ValueError(f"unknown command {command}")
        self.db.save_stock(p)
        return {"token": token, "status": p.status, "enabled": p.enabled, "quantity": p.quantity,
                "trade_limit": p.trade_limit}

    def snapshot(self, ctx) -> dict:
        stocks = []
        for token in self.tokens:
            inst = ctx.instrument(token)
            p = self.progress.get(token)
            real = self.real.stocks.get(token) if self.real else None
            ltp = ctx.ltp(token)
            ser = self.series.get(token, {})
            s2 = ser[self.role_minutes(2)].last(2) if self.role_minutes(2) in ser else []
            s5 = ser[self.role_minutes(5)].last(2) if self.role_minutes(5) in ser else []
            s15 = ser[self.role_minutes(15)].last(2) if self.role_minutes(15) in ser else []
            setup = real.setup if real else None
            ev = real.last_eval if real else {}
            stocks.append({
                "token": token, "symbol": inst.tradingsymbol, "ltp": ltp, "ready": self.ready(token),
                "degraded": self.degraded.get(token, ""),
                "progress": p.__dict__ if p else None,
                "phase": real.phase if real else "IDLE",
                "position": ctx.position(token).__dict__ if ctx.position(token) else None,
                "trend_2m": _trend(s2), "momentum_2m": _mom(s2), "adx_5m": _adx_dir(s5), "bias_15m": _bias(s15),
                "setup": None if setup is None else {
                    "candle": setup.candle.start.strftime("%d %b" if self.daily else "%H:%M"), "state": setup.state,
                    "trigger": setup.trigger, "stop": setup.stop,
                    "distance": round(ltp - setup.trigger, 2) if ltp else None},
                "failed": [k for k, v in ev.get("conditions", {}).items() if not v],
                "conditions": ev.get("conditions", {}),
                "filters": real.last_filters if real else {},
            })
        shadow = {r.v.id: {"description": r.v.description, "open": sum(1 for s in r.stocks.values()
                                                                        if s.phase == "IN_TRADE"),
                           "setups": sum(1 for s in r.stocks.values() if s.phase == "SETUP")}
                  for r in self.runners if not r.real}
        return {"strategy": f"{STRATEGY_ID}_{STRATEGY_VERSION}", "run_mode": self.runtime.get("run_mode"),
                "profile": self.profile.name, "timeframes": {role: str(tf) for role, tf in self.role_timeframes.items()},
                "monitored": len(self.tokens),
                "active_setups": sum(1 for s in (self.real.stocks.values() if self.real else []) if s.phase == "SETUP"),
                "stocks": stocks, "shadow": shadow}


def _trend(s):
    if len(s) < 2 or s[-1].sma200 is None:
        return None
    return {"sma20": round(s[-1].sma20, 2), "sma200": round(s[-1].sma200, 2),
            "above": s[-1].sma20 > s[-1].sma200, "rising": s[-1].sma20 > s[-2].sma20}


def _mom(s):
    if len(s) < 2 or s[-1].adx is None:
        return None
    return {"adx": round(s[-1].adx, 1), "adx_rising": s[-1].adx > s[-2].adx, "pdi": round(s[-1].plus_di, 1),
            "mdi": round(s[-1].minus_di, 1)}


def _adx_dir(s):
    if len(s) < 2 or s[-1].adx is None or s[-2].adx is None:
        return None
    return {"adx": round(s[-1].adx, 1), "rising": s[-1].adx > s[-2].adx}


def _bias(s):
    if not s or s[-1].plus_di is None:
        return None
    return {"adx": round(s[-1].adx, 1) if s[-1].adx else None, "bullish": s[-1].plus_di > s[-1].minus_di}
