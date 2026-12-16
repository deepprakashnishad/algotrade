"""MTF_ADX_PULLBACK_V1 plugged into the platform's Strategy interface.

Runs one REAL variant (V0 baseline, orders through the execution engine, which
is the paper broker unless live trading is explicitly authorised) and any
number of SHADOW variants (virtual fills only) on the same market data.
"""

from __future__ import annotations

import logging
from datetime import datetime, time
from pathlib import Path

from ...clock import at
from ...config import ChargesConfig
from ...indicators import IndicatorSeries, Snapshot
from ...models import Candle, Instrument, Tick
from ...strategy.base import Strategy, StrategyContext
from . import STRATEGY_ID, STRATEGY_VERSION
from .conditions import BuyRules
from .core import VariantRunner
from .executors import RealExecutor, VirtualBook
from .params import REAL_VARIANT, parse_params, parse_variants
from .persistence import StockProgress, StrategyDB

log = logging.getLogger("algotrade.strategy.mtf_adx")

TIMEFRAMES = (2, 5, 15)


class _View:
    """MarketView for the runners: completed-candle indicators + live data."""

    def __init__(self, strat: "MtfAdxPullbackStrategy", ctx: StrategyContext):
        self.strat = strat
        self.ctx = ctx
        self.session_open = strat.runtime.get("session_open", "09:15")
        self.charges: ChargesConfig = strat.runtime.get("charges") or ChargesConfig()

    def s(self, token: int, tf: int, k: int | None = None) -> list[Snapshot]:
        ser = self.strat.series[token][tf]
        return list(ser.snapshots) if k is None else ser.last(k)

    def forming2(self, token: int) -> Candle | None:
        return self.ctx.forming(token, 2)

    def instrument(self, token: int) -> Instrument:
        return self.ctx.instrument(token)

    def now(self) -> datetime:
        return self.ctx.now()

    def fresh(self, token: int) -> tuple[bool, str]:
        return self.ctx.data_fresh(token)

    def last_tick(self, token: int) -> Tick | None:
        return self.ctx.last_tick(token)


class MtfAdxPullbackStrategy(Strategy):
    timeframes = TIMEFRAMES
    tick_based = True

    def __init__(self, name, tokens, params=None, windows=None):
        raw = dict(params or {})
        self.watchlist_cfg = {w["symbol"]: w for w in raw.pop("watchlist", [])}
        variants_raw = raw.pop("shadow_variants", None)
        self.db_path = raw.pop("db_path", None)
        super().__init__(name, tokens, {}, windows)
        self.p = parse_params(raw)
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

    # ------------------------------------------------------------------ setup
    def configure_runtime(self, runtime: dict) -> None:
        self.runtime = runtime

    def _new_series(self, tf: int) -> IndicatorSeries:
        ip = self.p.indicators
        return IndicatorSeries(tf, ip.dmi_period, ip.sma_fast, ip.sma_slow, ip.volume_period,
                               history=max(400, ip.sma_slow + 50))

    def _rebuild(self, ctx: StrategyContext, token: int) -> None:
        self.series[token] = {}
        for tf in TIMEFRAMES:
            ser = self._new_series(tf)
            for c in ctx.candles(token, tf):
                ser.update(c)
            self.series[token][tf] = ser

    def on_start(self, ctx: StrategyContext) -> None:
        run_mode = self.runtime.get("run_mode", "paper")
        path = self.db_path or str(Path(self.runtime.get("data_dir", "./data")) / "strategy.sqlite")
        self.db = StrategyDB(path, run_mode)
        self.view = _View(self, ctx)
        for tok in self.tokens:
            self._rebuild(ctx, tok)
        self.progress = self.db.load_stocks()
        for tok in self.tokens:
            self._ensure_progress(ctx, tok)
        self.real = VariantRunner(REAL_VARIANT, self.p, RealExecutor(ctx), self.db, run_mode, real=True,
                                  progress=lambda t: self.progress[t], on_real_completed=self._completed,
                                  strategy_id=STRATEGY_ID, version=STRATEGY_VERSION)
        self.runners = [self.real]
        for v in self.shadow_cfg:
            book = VirtualBook(self.view.charges, self.p.virtual_slippage_ticks, on_closed=lambda t, i: None)
            self.runners.append(VariantRunner(v, self.p, book, self.db, run_mode, real=False,
                                              strategy_id=STRATEGY_ID, version=STRATEGY_VERSION))
        not_ready = [ctx.instrument(t).tradingsymbol for t in self.tokens if not self.ready(t)]
        if not_ready:
            log.warning("indicators not warmed up yet for %s (signals wait until they are)", not_ready)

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
        need = {2: ip.min_candles_2m, 5: ip.min_candles_5m, 15: ip.min_candles_15m}
        ser = self.series.get(token)
        if not ser:
            return False
        for tf, n in need.items():
            last = ser[tf].latest
            if ser[tf].count < n or last is None or last.adx is None:
                return False
        return ser[2].latest.sma200 is not None

    # ---------------------------------------------------------------- events
    def on_candle(self, ctx: StrategyContext, candle: Candle):
        ser = self.series.get(candle.token, {}).get(candle.timeframe)
        if ser is not None and ser.update(candle) is not None and candle.timeframe == 2:
            self._dirty.add(candle.token)
        return None

    def on_batch_end(self, ctx: StrategyContext) -> None:
        now = ctx.now()
        dirty, self._dirty = self._dirty, set()
        for token in sorted(dirty):
            if not self.ready(token):
                continue
            ser = self.series[token]
            ev = self.rules.mandatory(ser[2].last(2), ser[5].last(2), ser[15].last(2))
            for r in self.runners:
                r.stocks.setdefault(token, r.st(token)).degraded = self.degraded.get(token, "")
                r.st(token).last_eval = {"ok": ev.ok, "conditions": ev.conditions, "values": ev.values}
                r.on_2m_close(token, ev, self.view)
            last = ser[2].latest
            if last.bearish and not ev.ok and self.p.first_entry <= now.time() < self.p.last_entry:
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
                                 ev.failed, {"values": ev.values})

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
            s2, s5, s15 = (ser[tf].last(2) if tf in ser else [] for tf in TIMEFRAMES)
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
                    "candle": setup.candle.start.strftime("%H:%M"), "state": setup.state,
                    "trigger": setup.trigger, "stop": setup.stop,
                    "distance": round(ltp - setup.trigger, 2) if ltp else None},
                "failed": [k for k, v in ev.get("conditions", {}).items() if not v],
                "filters": real.last_filters if real else {},
            })
        shadow = {r.v.id: {"description": r.v.description, "open": sum(1 for s in r.stocks.values()
                                                                        if s.phase == "IN_TRADE"),
                           "setups": sum(1 for s in r.stocks.values() if s.phase == "SETUP")}
                  for r in self.runners if not r.real}
        return {"strategy": f"{STRATEGY_ID}_{STRATEGY_VERSION}", "run_mode": self.runtime.get("run_mode"),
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
