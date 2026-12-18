"""Local web dashboard and JSON API (stdlib only). Binds to 127.0.0.1. See docs/api.md.

- Reads live state from ``app.latest_snapshot`` (refreshed by the event loop
  every second) and statistics from the strategy's SQLite journal.
- Controls (enable/disable a stock, approve more testing, set quantity,
  add/remove watchlist symbols) are executed ON the event loop thread via
  ``app.post_command``, so they never race with trading logic.
- Replays run in a separate process (``replay_runs.ReplayJobs``). An opportunity scan runs in
  a thread and only reads prices (``opportunity_scan.Scanner``).
- Every POST must carry the per-process token (X-AlgoTrade-Token header), which
  blocks cross-site request forgery. Requests whose Host isn't this computer are
  refused, so a hostile site can't read the token by DNS rebinding.
- The page is the React app in ``frontend/``, built into ``algotrade/web``.
- ``python -m algotrade dashboard`` serves the same thing without trading: past
  results and replays only.
"""

from __future__ import annotations

import json
import logging
import secrets
import socket
import sqlite3
import sys
import threading
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

from . import replay_runs
from .clock import SystemClock
from .config import AppConfig
from .opportunity_scan import PAUSE_IN_APP, KitePrices, ScanBusy, Scanner
from .scanners.pipeline import PipelineJob
from .scanners.store import ScannerStore, StoreError
from .replay import check_replayable
from . import reports
from .strategies.mtf_adx.core import entry_rules
from .strategies.mtf_adx.params import REAL_VARIANT, parse_params, parse_variants, with_profile_window
from .journal import StrategyDB
from .strategy.base import Strategy
from .strategy.engine import load_strategy_class
from .strategy.instances import SELECTORS, instances, profile_params, selected_profiles, strategy_id
from .timeframes import DEFAULT_PROFILES, TradingProfile

log = logging.getLogger("algotrade.dashboard")

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
MAX_BODY = 64 * 1024
CHUNK = 16 * 1024
ENTRY_RULES = ("first_entry", "last_entry", "setup_valid_candles", "setup_low_invalidates")
MODES = ("REAL", "SHADOW", "REPLAY")
WEB_DIR = Path(__file__).parent / "web"
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
CSP = "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; " \
      "frame-ancestors 'none'"
NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>AlgoTrade</title>
<h1>The dashboard has not been built yet</h1>
<p>Install Node.js 20 or later, then run this in the project folder and reload:</p>
<pre>cd frontend
npm install
npm run build</pre>
<p>Trading is not affected. The API is available at <a href="/api/state">/api/state</a>.</p>"""


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def not_found(message: str = "not found") -> ApiError:
    return ApiError(404, "NOT_FOUND", message)


def _int(q: dict, key: str, default: int, low: int, high: int | None = None) -> int:
    try:
        n = max(low, int(q.get(key, default)))
    except ValueError:
        raise ValueError(f"{key} must be an integer") from None
    return n if high is None else min(n, high)


def _choice(q: dict, key: str, allowed: tuple, default: str | None = None) -> str | None:
    value = q.get(key, default)
    if value is not None and value not in allowed:
        raise ValueError(f"{key} must be one of {', '.join(allowed)}")
    return value


class _Server(ThreadingHTTPServer):
    # On Windows this flag would let two dashboards share one port unnoticed.
    allow_reuse_address = sys.platform != "win32"


def check_port(port: int) -> None:
    with socket.socket() as probe:
        if sys.platform != "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"Port {port} is in use. Close the other AlgoTrade dashboard first, "
                             "or change dashboard_port.") from None


class OfflineApp:
    """Stands in for the trading app when only past results are shown."""

    latest_snapshot: dict = {}
    strategies = SimpleNamespace(strategies=[])

    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.clock = SystemClock()

    def post_command(self, fn):
        raise ApiError(409, "CONFLICT", "the trading app is not running")


def _strategy_config(cfg: AppConfig) -> dict | None:
    return next((sc for sc in cfg.strategies if "mtf_adx" in sc.get("class", "")), None)


def _strategies(cfg: AppConfig) -> dict[str, tuple[dict, type[Strategy]]]:
    """Config entry and class per strategy name. One that can't be loaded is left out: the
    dashboard of past results must open anyway."""
    out = {}
    for sc in cfg.strategies:
        try:
            out[sc["name"]] = (sc, load_strategy_class(sc["class"]))
        except Exception:
            log.exception("strategy %s can't be loaded", sc.get("name"))
    return out


def _watchlist(cfg: AppConfig) -> list[str]:
    """The symbols of every strategy that isn't only for replays."""
    from .app import strategy_symbols
    entries = [e for e in cfg.strategies or [{}] if not e.get("replay_only")]
    return list(dict.fromkeys(s for e in entries for s in strategy_symbols(cfg, e)))


def build_dashboard(app, cfg: AppConfig, config_path: str, trading: bool = True,
                    port: int | None = None) -> "Dashboard":
    sc = _strategy_config(cfg) or {}
    running = app.strategies.strategies
    strategy = next((s for s in running if getattr(s, "db", None)), next(iter(running), None))
    db = getattr(strategy, "db", None)
    from .app import journal_path
    db_path = db.path if db else str(journal_path(cfg))
    replay_dir = Path(cfg.data_dir) / "replay"
    variants = ["V0", *(v.id for v in parse_variants(sc.get("params", {}).get("shadow_variants")) if v.id != "V0")]
    jobs = replay_runs.ReplayJobs(replay_dir, config_path, {**DEFAULT_PROFILES, **cfg.trading_profiles}, variants,
                                  cfg.session, app.clock, strategies=_strategies(cfg))
    watchlist = lambda: _watchlist(cfg)
    prices = KitePrices(cfg, app.clock, pause_in_market_hours=PAUSE_IN_APP)
    pipelines = PipelineJob(prices, app.clock, ScannerStore(Path(cfg.data_dir) / "scanners.json"), watchlist)
    return Dashboard(app, strategy.name if strategy else "", db_path, cfg.mode,
                     port=cfg.dashboard_port if port is None else port,
                     add_symbol=getattr(app, "add_symbol", None), remove_symbol=getattr(app, "remove_symbol", None),
                     replay_dir=replay_dir, jobs=jobs, trading=trading,
                     scanner=Scanner(prices, app.clock, watchlist), pipelines=pipelines)


def serve_offline(cfg: AppConfig, config_path: str) -> None:
    """``python -m algotrade dashboard``: no feed, no broker, no orders."""
    port = cfg.dashboard_port or 8765
    check_port(port)
    dash = build_dashboard(OfflineApp(cfg), cfg, config_path, trading=False, port=port)
    dash.start()
    print(f"Dashboard (no trading): {dash.url}\nPress Ctrl+C to stop.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        dash.stop()
        dash.db.close()


class Dashboard:
    def __init__(self, app, strategy_name: str, db_path: str, run_mode: str, host: str = "127.0.0.1",
                 port: int = 8765, add_symbol=None, remove_symbol=None, replay_dir=None, jobs=None,
                 trading: bool = True, scanner: Scanner | None = None, pipelines: PipelineJob | None = None):
        self.app = app
        self.scanner = scanner
        self.pipelines = pipelines
        self.trading = trading
        self.strategy_name = strategy_name
        self.db = StrategyDB(db_path, run_mode)
        self.run_mode = run_mode
        self.token = secrets.token_urlsafe(24)
        self.add_symbol = add_symbol
        self.remove_symbol = remove_symbol
        self.server = _Server((host, port), self._handler())
        self.url = f"http://{host}:{port}/"
        self.replay_dir = replay_dir
        self.jobs: replay_runs.ReplayJobs | None = jobs

    def start(self) -> None:
        threading.Thread(target=self.server.serve_forever, args=(0.1,), name="dashboard", daemon=True).start()
        log.info("Dashboard at %s", self.url)

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        if self.jobs:
            self.jobs.stop()
        for job in (self.scanner, self.pipelines):
            if job:
                job.stop()

    # ------------------------------------------------------------------ data
    def _run_dir(self, run_id: str) -> Path:
        run_dir = replay_runs.find_run(self.replay_dir, run_id)
        if run_dir is None:
            raise not_found(f"no replay run {run_id!r}")
        return run_dir

    @contextmanager
    def journal(self, q: dict):
        """The live journal, or a replay's when the request has ``run=<id>``."""
        if "run" not in q:
            yield self.db
            return
        run_dir = self._run_dir(q["run"])
        if not (run_dir / "replay.sqlite").exists():
            raise ApiError(409, "NOT_READY", "this replay has no results yet")
        with replay_runs.open_results(run_dir) as db:
            yield db

    def _running_replay(self) -> str | None:
        """Also marks a job that died without reporting as failed."""
        return self.jobs.running() if self.jobs else None

    def health(self) -> tuple[dict, int]:
        try:
            n = self.db.query("SELECT COUNT(*) AS n FROM trades")[0]["n"]
            database = {"ready": True, "trades": n}
        except sqlite3.Error as exc:
            database = {"ready": False, "error": str(exc)}
        stamp = (self.app.latest_snapshot or {}).get("time")
        age = (self.app.clock.now() - datetime.fromisoformat(stamp)).total_seconds() if stamp else None
        loop = {"ready": age is not None and age < 10, "snapshot_age_s": age}
        ok = database["ready"] and (loop["ready"] or not self.trading)
        return {"status": "ok" if ok else "degraded", "mode": self.run_mode, "trading": self.trading,
                "database": database, "event_loop": loop,
                "running_replay": self._running_replay()}, 200 if database["ready"] else 503

    def session(self) -> dict:
        return {"token": self.token, "mode": self.run_mode, "trading": self.trading,
                "strategies": [s.name for s in self.app.strategies.strategies],
                "replay_jobs_available": self.jobs is not None}

    def config(self) -> dict:
        """The settings in use, for display. Only named sections are sent, never
        credentials, their variable names or file paths."""
        cfg: AppConfig = self.app.cfg
        sc = _strategy_config(cfg) or {"params": {}}
        hidden = ("watchlist", "shadow_variants", "db_path", *SELECTORS)
        raw = {k: v for k, v in sc["params"].items() if k not in (*hidden, "per_profile")}
        params = asdict(parse_params(raw))
        for key in ENTRY_RULES:  # shown per profile
            params.pop(key)
        configured = _strategy_config(cfg) is not None or not cfg.strategies

        def profile(p: TradingProfile) -> dict:
            if not configured:
                return {**self._profile(p), "entry_rules": None, "changes": {}}
            own = {k: v for k, v in profile_params(sc["params"], p.name).items() if k not in hidden}
            changes = sc["params"].get("per_profile", {}).get(p.name, {})
            flat = {f"{k}.{sub}" if sub else k: x for k, v in changes.items()
                    for sub, x in (v.items() if isinstance(v, dict) else [("", v)])}
            return {**self._profile(p), "entry_rules": entry_rules(parse_params(with_profile_window(own, p))),
                    "changes": {k: v for k, v in flat.items() if k not in ENTRY_RULES}}

        filters, indicators = params.pop("filters"), params.pop("indicators")
        from .app import strategy_symbols
        variants = [REAL_VARIANT, *(v for v in parse_variants(sc["params"].get("shadow_variants")) if v.id != "V0")]
        if not configured:  # these describe MTF_ADX_PULLBACK only
            params, filters, indicators, variants = {}, {}, {}, []
        sessions = cfg.sessions()
        entries = [e for e in cfg.strategies or [sc] if not e.get("replay_only")]
        return {
            "mode": cfg.mode, "session": asdict(cfg.session), "risk": asdict(cfg.risk),
            "execution": asdict(cfg.execution), "paper": asdict(cfg.paper), "charges": asdict(cfg.charges),
            "strategy": params, "filters": filters, "indicators": indicators,
            "watchlist": _watchlist(cfg),
            "active_profiles": list(dict.fromkeys(p for e in entries for p in selected_profiles(e.get("params", {})))),
            "strategies": [{**self._strategy(e, klass, {**DEFAULT_PROFILES, **cfg.trading_profiles}),
                            "symbols": strategy_symbols(cfg, e), "allowed_sessions": self._sessions(cfg, e)}
                           for e, klass in _strategies(cfg).values()],
            "market_sessions": {"enabled": sessions.enabled, "sessions": [
                {"name": s.name, "start": f"{s.start:%H:%M}", "end": f"{s.end:%H:%M}"} for s in sessions.sessions]},
            "profiles": [profile(p) for p in {**DEFAULT_PROFILES, **cfg.trading_profiles}.values()],
            "variants": [{**asdict(v), "shadow": v.id != "V0"} for v in variants]}

    @staticmethod
    def _strategy(entry: dict, klass: type[Strategy], profiles: dict[str, TradingProfile]) -> dict:
        """``choices``: for every profile, the candles the strategy would run on. One that
        uses a single candle can have several choices."""
        params = entry.get("params", {})
        single = klass.single_timeframe
        choices = {}
        for name in profiles:
            tfs = params.get("timeframes", params.get("timeframe")) if single else None
            tfs = tfs.get(name) if isinstance(tfs, dict) else tfs
            own = {k: v for k, v in params.items() if k not in SELECTORS}
            try:
                found = instances({**entry, "params": {**own, "profile": name, **({"timeframes": tfs} if tfs else {})}},
                                  klass, profiles)
            except ValueError:  # for example a daily candle on an intraday profile
                try:
                    found = instances({**entry, "params": {**own, "profile": name}}, klass, profiles)
                except ValueError:
                    found = []  # the strategy can't run on this profile
            choices[name] = [{r: str(tf) for r, tf in i.timeframes.items()} for i in found]
        return {"name": entry["name"], "id": strategy_id(entry, klass), "version": klass.version,
                "profiles": selected_profiles(params), "single_timeframe": single, "choices": choices,
                "has_variants": klass.own_journal, "replay_only": entry.get("replay_only", False)}

    @staticmethod
    def _sessions(cfg: AppConfig, entry: dict) -> dict[str, list[str] | None]:
        """The market sessions the entry may open positions in, per profile. None: any time."""
        sessions, profiles = cfg.sessions(), {**DEFAULT_PROFILES, **cfg.trading_profiles}
        out = {}
        for name in profiles:
            gate = sessions.gate(sessions.allowed(entry, profiles[name]))
            out[name] = [s for s in sessions.names if s in gate.allowed] if gate.active else None
        return out

    @staticmethod
    def _profile(p: TradingProfile) -> dict:
        try:
            check_replayable(p)
            problem = None
        except ValueError as exc:
            problem = str(exc)
        return {"name": p.name, "timeframes": {role: str(tf) for role, tf in p.roles.items()},
                "overnight": p.overnight, "live_enabled": p.live_enabled, "replay_problem": problem}

    def _filters(self, q: dict) -> dict:
        where: dict = {}
        for key, value in (("mode", _choice(q, "mode", MODES)),
                           ("run_mode", _choice(q, "run_mode", ("paper", "live", "replay"))),
                           ("strategy_id", q.get("strategy")),
                           *((k, q.get(k)) for k in ("symbol", "variant", "profile", "exit_reason"))):
            if value:
                where[f"{key} ="] = value
        for key, comparison in (("date_from", "trading_date >="), ("date_to", "trading_date <=")):
            if key in q:
                try:
                    where[comparison] = date.fromisoformat(q[key]).isoformat()
                except ValueError:
                    raise ValueError(f"{key} must be YYYY-MM-DD") from None
        return where

    def trade_page(self, q: dict) -> dict:
        where = self._filters(q)
        limit, offset = _int(q, "limit", 300, 1, 1000), _int(q, "offset", 0, 0)
        sort, order = q.get("sort", "exit_ts"), _choice(q, "order", ("asc", "desc"), "desc")
        with self.journal(q) as db:
            rows, total = reports.trade_page(db, where, sort, order == "desc", limit, offset)
        return {"items": rows, "total": total, "limit": limit, "offset": offset, "sort": sort, "order": order}

    def performance(self, q: dict) -> dict:
        variant = q.get("variant", "V0")
        where = self._filters({k: v for k, v in q.items() if k != "variant"})
        with self.journal(q) as db:
            return reports.performance(db, where, variant)

    def trade(self, trade_id: str, q: dict) -> dict:
        with self.journal(q) as db:
            rows = db.query("SELECT * FROM trades WHERE trade_id=?", (trade_id,))
            t = rows[0] if rows else None
            if t:
                t["details"] = json.loads(t["details"] or "{}")
                sig = t["details"].get("signal") or {}
                if sig.get("setup_by"):
                    found = self._setups(db, "variant=? AND token=? AND setup_start=?",
                                         (sig["setup_by"], t["token"], sig["setup_facts"]["confirmed"]), 1, 0)
                    t["setup"] = found[0] if found else None
        if t is None:
            raise not_found(f"no trade {trade_id!r}")
        return t

    @staticmethod
    def _setups(db, where: str, args: tuple, limit: int, offset: int) -> list[dict]:
        rows = db.query("SELECT variant, token, symbol, setup_start, trading_date, profile, outcome, reasons, details "
                        f"FROM setups WHERE {where} ORDER BY setup_start DESC, token LIMIT ? OFFSET ?",
                        (*args, limit, offset))
        return [{**r, "reasons": json.loads(r["reasons"] or "[]"), "details": json.loads(r["details"] or "{}")}
                for r in rows]

    def setups(self, q: dict) -> dict:
        """Setups of strategies that draw them. ``strategy``: an instance (``name:profile:candle``)."""
        limit, offset = _int(q, "limit", 50, 1, 200), _int(q, "offset", 0, 0)
        where, args = ["json_extract(details, '$.candles') IS NOT NULL"], []
        for key, column in (("strategy", "variant"), ("symbol", "symbol"), ("outcome", "outcome")):
            if q.get(key):
                where.append(f"{column}=?")
                args.append(q[key])
        if "run" not in q:
            where.append("run_mode=?")
            args.append(self.run_mode)
        cond = " AND ".join(where)
        with self.journal(q) as db:
            counts = db.query(f"SELECT outcome, reasons, COUNT(*) AS n FROM setups WHERE {cond} GROUP BY 1, 2 "
                              "ORDER BY n DESC", tuple(args))
            items = self._setups(db, cond, tuple(args), limit, offset)
        return {"items": items, "total": sum(c["n"] for c in counts), "limit": limit, "offset": offset,
                "counts": [{**c, "reasons": json.loads(c["reasons"] or "[]")} for c in counts]}

    def report_inventory(self) -> list[dict]:
        return [{"name": name, "filename": f"{name}.csv", "content_type": "text/csv"} for name in reports.REPORTS] + [
            {"name": "summary", "filename": "summary.md", "content_type": "text/markdown"}]

    def report(self, filename: str, q: dict) -> tuple[bytes, str]:
        item = next((r for r in self.report_inventory() if r["filename"] == filename), None)
        if item is None:
            raise not_found(f"no report {filename!r}")
        mode = _choice(q, "mode", MODES)
        with self.journal(q) as db:
            rows = reports.load_rows(db, mode)
        if item["name"] == "summary":
            run = replay_runs.read_meta(self._run_dir(q["run"])) if q.get("run") else None
            text = reports.summary_markdown(rows, run=run)
        else:
            text = reports.report_csv(rows, item["name"])
        return text.encode("utf-8"), f"{item['content_type']}; charset=utf-8"

    def replays(self) -> list[dict]:
        self._running_replay()
        return replay_runs.list_runs(self.replay_dir)

    def replay(self, run_id: str) -> dict:
        self._running_replay()
        run_dir = self._run_dir(run_id)
        out = replay_runs.describe(run_id, run_dir)
        rows = []
        if out["results_available"]:
            try:
                with replay_runs.open_results(run_dir) as db:
                    rows = reports.load_rows(db, details=False)
            except sqlite3.OperationalError:
                pass  # the file exists but nothing is written yet
        try:
            out["session_comparison"] = json.loads((run_dir / "sessions.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out["session_comparison"] = None  # the replay was run without it, or hasn't got there yet
        samples = {"ALL": rows}
        split = out.get("out_of_sample_from")
        if split:
            samples["IN_SAMPLE"] = [r for r in rows if r["trading_date"] < split]
            samples["OUT_OF_SAMPLE"] = [r for r in rows if r["trading_date"] >= split]
        out["by_variant"] = [{"sample": name, "variant": g.pop("group"), **g} for name, rs in samples.items()
                             for g in reports.group_metrics(rs, lambda r: r["variant"])]
        return out

    def state(self) -> dict:
        snap = {"mode": self.run_mode, **(self.app.latest_snapshot or {}), "trading": self.trading}
        real = reports.load_rows(self.db, "REAL", self.run_mode, details=False)
        snap["summary_real"] = reports.metrics(real)
        by_stock = {g["group"][1]: g for g in reports.group_metrics(real, lambda r: ("REAL", r["symbol"]))}
        snap["stock_metrics"] = by_stock
        return snap

    def shadow(self) -> list[dict]:
        rows = [r for r in reports.load_rows(self.db, details=False) if r["mode"] in ("SHADOW", "REAL")]
        several = len({r.get("strategy_id") for r in rows}) > 1
        return reports.group_metrics(rows, lambda r: f"{r['mode']}:" + (f"{r['strategy_id']}:" if several else "")
                                     + r["variant"])

    # -------------------------------------------------------------- commands
    def stock_command(self, token: str, command: str, body: dict) -> dict:
        args = {**body, "token": int(token)}
        strategy = args.pop("strategy", None) or self.strategy_name
        if command == "set_quantity" and type(args.get("quantity")) is not int:
            raise ValueError("quantity must be a whole number")
        return self.app.post_command(
            lambda: self.app.strategies.command(strategy, command, args)).result(timeout=10)

    def watchlist_command(self, action: str, body: dict) -> dict:
        if action not in ("add", "remove"):
            raise not_found()
        fn = self.add_symbol if action == "add" else self.remove_symbol
        if fn is None:
            raise ApiError(409, "CONFLICT", "watchlist changes are not available in this mode")
        symbol = body.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol is required")
        return self.app.post_command(lambda: fn(symbol.strip())).result(timeout=120)

    def _need_jobs(self) -> replay_runs.ReplayJobs:
        if self.jobs is None:
            raise ApiError(409, "CONFLICT", "replay jobs are not available")
        return self.jobs

    def _need_scanner(self) -> Scanner:
        if self.scanner is None:
            raise ApiError(409, "CONFLICT", "the opportunity scanner is not available")
        return self.scanner

    def _need_pipelines(self) -> PipelineJob:
        if self.pipelines is None:
            raise ApiError(409, "CONFLICT", "scanners are not available")
        return self.pipelines

    def _scanning(self) -> bool:
        return any(job and job.running() for job in (self.scanner, self.pipelines))

    def start_scan(self, job: Scanner | PipelineJob, body: dict) -> dict:
        if self._running_replay():  # all of them download from Kite
            raise ApiError(409, "CONFLICT", "a replay is running; scan when it has finished")
        if self._scanning():
            raise ApiError(409, "CONFLICT", "another scan is running; try again when it has finished")
        return job.start(body)

    def scanner_command(self, table: str, action: str, body: dict) -> dict:
        """Saves or deletes a scanner or a pipeline; the answer is the new state."""
        jobs = self._need_pipelines()
        calls = {("scanners", "save"): jobs.store.save_scanner, ("pipelines", "save"): jobs.store.save_pipeline,
                 ("scanners", "delete"): lambda b: jobs.store.delete_scanner(b.get("id")),
                 ("pipelines", "delete"): lambda b: jobs.store.delete_pipeline(b.get("id"))}
        if (table, action) not in calls:
            raise not_found()
        try:
            saved = calls[table, action](body)
        except KeyError:
            raise not_found("it no longer exists; reload the page") from None
        return {**jobs.state(), "saved": saved}

    def start_replay(self, body: dict) -> dict:
        if self._scanning():
            raise ApiError(409, "CONFLICT", "a scan is running; try again when it has finished")
        return self._need_jobs().start(body)

    # --------------------------------------------------------------- routing
    def get(self, path: list[str], q: dict) -> tuple[object, int]:
        match path:
            case ["health"]:
                return self.health()
            case ["session"]:
                return self.session(), 200
            case ["config"]:
                return self.config(), 200
            case ["performance"]:
                return self.performance(q), 200
            case ["state"]:
                return self.state(), 200
            case ["shadow"]:
                return self.shadow(), 200
            case ["trades"]:
                return self.trade_page(q), 200
            case ["trades" | "trade", trade_id]:
                return self.trade(trade_id, q), 200
            case ["setups"]:
                return self.setups(q), 200
            case ["opportunity"]:
                return self._need_scanner().state(), 200
            case ["scanners"]:
                return self._need_pipelines().state(), 200
            case ["reports"]:
                return {"items": self.report_inventory()}, 200
            case ["replays"]:
                return {"items": self.replays()}, 200
            case ["replays", run_id]:
                return self.replay(run_id), 200
        raise not_found()

    def post(self, path: list[str], body: dict) -> tuple[object, int]:
        match path:
            case ["stock", token, command]:
                return self.stock_command(token, command, body), 200
            case ["watchlist", action]:
                return self.watchlist_command(action, body), 200
            case ["replay"]:
                return self.start_replay(body), 202
            case ["opportunity"]:
                return self.start_scan(self._need_scanner(), body), 202
            case ["pipelines", "run"]:
                return self.start_scan(self._need_pipelines(), body), 202
            case ["scanners" | "pipelines" as table, action]:
                return self.scanner_command(table, action, body), 200
            case ["replays", run_id, "cancel"]:
                self._run_dir(run_id)
                return self._need_jobs().cancel(run_id), 200
        raise not_found()

    # --------------------------------------------------------------- handler
    def _handler(self):
        dash = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # quiet
                log.debug(fmt, *args)

            def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy", CSP)
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                # One large send over loopback can hang on Windows and end in a
                # reset (seen from 100 KB up). Small pieces don't.
                for i in range(0, len(body), CHUNK):
                    self.wfile.write(body[i:i + CHUNK])

            def _json(self, obj, code=200):
                self._send(code, json.dumps(obj, default=str, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

            def _check_host(self) -> None:
                try:
                    host = urlsplit(f"//{self.headers.get('Host', '')}").hostname
                except ValueError:
                    host = None
                if host not in LOCAL_HOSTS:
                    raise ApiError(403, "FORBIDDEN", "only local requests are allowed")

            def _answer(self, fn) -> None:
                """Runs ``fn`` and turns every failure into ``{"error", "code"}``."""
                try:
                    self._check_host()
                    return fn()
                except ConnectionError:
                    return  # the browser went away
                except ApiError as exc:
                    status, code, message = exc.status, exc.code, str(exc)
                except StoreError as exc:
                    status, code, message = 503, "STORE_UNAVAILABLE", str(exc)
                except (replay_runs.JobConflict, ScanBusy) as exc:
                    status, code, message = 409, "CONFLICT", str(exc)
                except FutureTimeout:
                    status, code, message = 504, "TIMEOUT", "the trading loop did not answer; the command may still run"
                except (ValueError, TypeError) as exc:
                    status, code, message = 400, "BAD_REQUEST", str(exc)
                except sqlite3.Error as exc:
                    log.exception("dashboard database error")
                    status, code, message = 503, "DATABASE_UNAVAILABLE", str(exc)
                except Exception as exc:
                    log.exception("dashboard request failed")
                    status, code, message = 500, "INTERNAL_ERROR", str(exc) or type(exc).__name__
                self._json({"error": message, "code": code}, status)

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                parts = [unquote(p) for p in u.path.split("/") if p]

                def answer():
                    if not parts:
                        page = WEB_DIR / "index.html"
                        body = page.read_bytes() if page.exists() else NOT_BUILT.encode("utf-8")
                        self._send(200, body, MIME[".html"])
                    elif parts[0] == "assets" and len(parts) == 2:
                        # only names that are listed in the folder, so no path tricks
                        file = next((f for f in (WEB_DIR / "assets").glob("*") if f.name == parts[1]), None)
                        if file is None or file.suffix not in MIME:
                            raise not_found()
                        self._send(200, file.read_bytes(), MIME[file.suffix])
                    elif parts[0] == "reports" and len(parts) == 2:
                        body, ctype = dash.report(parts[1], q)
                        self._send(200, body, ctype, {"Content-Disposition": f'attachment; filename="{parts[1]}"'})
                    elif parts[0] == "api":
                        self._json(*dash.get(parts[1:], q))
                    else:
                        raise not_found()
                self._answer(answer)

            def do_POST(self):
                # Read the body before any refusal: closing a connection with
                # unread data makes Windows reset it, and the answer is lost.
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                raw = self.rfile.read(n) if 0 <= n <= MAX_BODY else None
                parts = [unquote(p) for p in urlparse(self.path).path.split("/") if p]

                def answer():
                    sent = self.headers.get("X-AlgoTrade-Token", "")
                    if not secrets.compare_digest(sent.encode(), dash.token.encode()):
                        raise ApiError(403, "FORBIDDEN", "missing or wrong X-AlgoTrade-Token header")
                    if raw is None:
                        raise ApiError(413, "TOO_LARGE", f"the body must be at most {MAX_BODY} bytes")
                    body = json.loads(raw or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError("the body must be a JSON object")
                    if parts[:1] != ["api"]:
                        raise not_found()
                    self._json(*dash.post(parts[1:], body))
                self._answer(answer)

        return H
