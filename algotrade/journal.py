"""The trade journal of every strategy (SQLite): real, shadow and replay trades.
For MTF_ADX_PULLBACK also per-stock testing progress and setup outcomes.

Journal writes are queued to a background thread so they never block the tick
path. Stock-progress writes are synchronous: trade counts must not be lost.
"""

from __future__ import annotations

import json
import logging
import queue
import sqlite3
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .market_sessions import MarketSessions
from .models import Direction
from .strategy.base import Signal
from .strategy.stops import PriceRef

STATUSES = ("NOT_STARTED", "TESTING", "REVIEW_PENDING", "APPROVED", "DISABLED")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stocks (
    run_mode TEXT NOT NULL, token INTEGER NOT NULL, symbol TEXT NOT NULL, exchange TEXT NOT NULL,
    enabled INTEGER NOT NULL, quantity INTEGER NOT NULL, completed INTEGER NOT NULL,
    trade_limit INTEGER NOT NULL, status TEXT NOT NULL, strategy_version TEXT NOT NULL,
    updated_at TEXT, PRIMARY KEY (run_mode, token)
);
CREATE TABLE IF NOT EXISTS trades (
    trade_id TEXT PRIMARY KEY, strategy_id TEXT, strategy_version TEXT, variant TEXT, mode TEXT,
    run_mode TEXT, profile TEXT, timeframes TEXT, token INTEGER, symbol TEXT, trading_date TEXT,
    signal_ts TEXT, entry_ts TEXT, exit_ts TEXT, entry_mode TEXT, exit_mode TEXT, qty INTEGER,
    theoretical_entry REAL, entry_price REAL, exit_price REAL, initial_stop REAL, final_stop REAL,
    initial_risk REAL, gross_pnl REAL, charges REAL, net_pnl REAL, gross_r REAL, net_r REAL,
    mfe_r REAL, mae_r REAL, exit_reason TEXT, duration_s REAL, reached_1r INTEGER, reached_2r INTEGER,
    reached_3r INTEGER, reached_4r INTEGER, reached_5r INTEGER, entry_slippage REAL, exit_slippage REAL,
    ambiguous INTEGER DEFAULT 0, details TEXT, direction TEXT,
    signal_session TEXT, entry_session TEXT, exit_session TEXT
);
CREATE INDEX IF NOT EXISTS trades_variant ON trades(mode, variant);
CREATE TABLE IF NOT EXISTS rejected_signals (  -- only those stopped by the market session filter
    run_mode TEXT NOT NULL, strategy TEXT NOT NULL, profile TEXT, token INTEGER, symbol TEXT, ts TEXT, session TEXT,
    signal_ts TEXT, signal_session TEXT, direction TEXT, price REAL, reason TEXT
);
CREATE TABLE IF NOT EXISTS open_trades (  -- setups and trades that outlive the day, restored at the next start
    run_mode TEXT NOT NULL, profile TEXT NOT NULL, variant TEXT NOT NULL, token INTEGER NOT NULL,
    state TEXT NOT NULL, PRIMARY KEY (run_mode, profile, variant, token)
);
"""
# ``profile`` is part of the key: two profiles can have a setup on the same stock at the same time.
SETUPS = """
CREATE TABLE IF NOT EXISTS setups (
    variant TEXT, token INTEGER, symbol TEXT, setup_start TEXT, trading_date TEXT, run_mode TEXT,
    outcome TEXT, reasons TEXT, details TEXT, updated_at TEXT, profile TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (run_mode, profile, variant, token, setup_start)
);
"""


def exit_code(reason: str, stop_gain: float | None) -> str:
    """One spelling for an exit reason, live and in replay. ``stop_gain``: profit per
    share locked in by the final stop."""
    if reason.startswith("SQUAREOFF"):
        return "KILL_SWITCH" if "kill switch" in reason else "SQUARE_OFF"
    if reason.startswith("STRATEGY:"):
        return reason.split(":", 1)[1]
    if reason == "STOP":
        gain = round(stop_gain or 0.0, 4) if stop_gain is not None else -1
        return "PROFIT_LOCK_STOP" if gain > 0 else "BREAKEVEN_STOP" if gain == 0 else "STOP_LOSS"
    return reason or "UNKNOWN"


def trade_row(rec, *, trade_id: str, strategy_id: str, version: str, profile: str, timeframes: dict[str, str],
              mode: str, run_mode: str, token: int, symbol: str, signal: Signal, decision_price: float,
              initial_stop: float | None, high: float | None, low: float | None, ambiguous: bool = False) -> dict:
    """Journal row of one closed trade of any strategy. ``rec`` is its TradeRecord.
    ``initial_stop`` is on the price that was traded, or None when the stop watches
    another instrument (an option traded on its underlying): R is then unknown."""
    sign = rec.side.sign
    final = rec.meta.get("final_stop") if initial_stop is not None else None
    risk = (rec.entry_price - initial_stop) * sign if initial_stop is not None else None
    risk = risk if risk and risk > 0 else None

    def r(price: float | None) -> float | None:
        return round((price - rec.entry_price) * sign / risk, 4) if risk and price is not None else None

    best, worst = (high, low) if sign > 0 else (low, high)
    mfe = r(best)
    ts = signal.ts or rec.entry_time
    return {
        "trade_id": trade_id, "strategy_id": strategy_id, "strategy_version": version, "variant": "V0",
        "mode": mode, "run_mode": run_mode, "profile": profile, "timeframes": json.dumps(timeframes, sort_keys=True),
        "direction": rec.side.value, "token": token, "symbol": symbol, "trading_date": ts.date().isoformat(),
        "signal_ts": ts.isoformat(), "entry_ts": rec.entry_time.isoformat(), "exit_ts": rec.exit_time.isoformat(),
        "entry_mode": "LIMIT" if signal.limit_price is not None else "MARKET",
        "exit_mode": {"FixedStop": "FIXED_STOP", "TrailingStop": "TRAILING_STOP", "StructureStop": "STRUCTURE_STOP"}[
            type(signal.stop).__name__],
        "qty": rec.qty, "theoretical_entry": decision_price, "entry_price": rec.entry_price,
        "exit_price": rec.exit_price, "initial_stop": initial_stop, "final_stop": final,
        "initial_risk": round(risk, 4) if risk else None, "gross_pnl": rec.gross_pnl, "charges": rec.charges,
        "net_pnl": rec.net_pnl, "gross_r": r(rec.exit_price),
        "net_r": round(rec.net_pnl / (risk * rec.qty), 4) if risk and rec.qty else None,
        "mfe_r": mfe, "mae_r": r(worst),
        "exit_reason": exit_code(rec.exit_reason, (final - rec.entry_price) * sign if final is not None else None),
        "duration_s": (rec.exit_time - rec.entry_time).total_seconds(),
        **{f"reached_{n}r": int(mfe >= n) if mfe is not None else None for n in (1, 2, 3, 4, 5)},
        "entry_slippage": rec.slippage, "exit_slippage": rec.meta.get("exit_slippage"), "ambiguous": int(ambiguous),
        "details": {
            "reason": signal.reason, "signal": signal.meta,
            "signal_direction": "BULLISH" if signal.direction is Direction.BULLISH else "BEARISH",
            "signal_candle": signal.candle_start.isoformat() if signal.candle_start else None,
            "stop": str(signal.stop), "stop_watches": "traded price" if signal.stop.ref is PriceRef.TRADED else "signal price",
            "target": str(signal.target) if signal.target else None,
            "target_rr": signal.target.rr if signal.target else None,
            "stop_history": rec.meta.get("stop_history", []), "latency": rec.meta.get("latency", {}),
            "broker_exit_reason": rec.exit_reason, "hypothetical": mode != "REAL", "profile": profile,
            "timeframes": timeframes},
    }


@dataclass
class StockProgress:
    token: int
    symbol: str
    exchange: str = "NSE"
    enabled: bool = False
    quantity: int = 1
    completed: int = 0
    trade_limit: int = 10
    status: str = "NOT_STARTED"
    strategy_version: str = "MTF_ADX_PULLBACK_V1"

    @property
    def real_entries_allowed(self) -> tuple[bool, str]:
        if not self.enabled or self.status == "DISABLED":
            return False, "STOCK_DISABLED"
        if self.status == "REVIEW_PENDING":
            return False, "REVIEW_PENDING"
        if self.completed >= self.trade_limit:
            return False, "TESTING_QUOTA_COMPLETE"
        return True, ""


class StrategyDB:
    def __init__(self, path: str | Path, run_mode: str, sessions: MarketSessions | None = None):
        """``sessions`` label every trade; default: the standard ones."""
        self.sessions = sessions or MarketSessions()
        self.path = str(path)
        self.run_mode = run_mode
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        existing = {r[1] for r in self._db.execute("PRAGMA table_info(trades)")}
        for column in ("profile", "timeframes", "direction", "signal_session", "entry_session",
                       "exit_session"):  # older files: their trades keep an empty value
            if column not in existing:
                self._db.execute(f"ALTER TABLE trades ADD COLUMN {column} TEXT")
        columns = {r[1] for r in self._db.execute("PRAGMA table_info(setups)")}
        if columns and "profile" not in columns:  # older file: rebuild, since a primary key can't be changed
            self._db.executescript(
                "BEGIN IMMEDIATE; ALTER TABLE setups RENAME TO setups_old;" + SETUPS
                + "INSERT INTO setups SELECT *, '' FROM setups_old; DROP TABLE setups_old; COMMIT;")
        self._db.executescript(SETUPS)
        self._lock = threading.Lock()
        self._q: queue.Queue = queue.Queue()
        self._cols: list[str] | None = None
        self._writer = threading.Thread(target=self._run, name="strategy-db", daemon=True)
        self._writer.start()

    # ---- stocks (synchronous) -------------------------------------------
    def load_stocks(self) -> dict[int, StockProgress]:
        with self._lock:
            rows = self._db.execute(
                "SELECT token, symbol, exchange, enabled, quantity, completed, trade_limit, status, strategy_version "
                "FROM stocks WHERE run_mode=?", (self.run_mode,)).fetchall()
        return {r[0]: StockProgress(r[0], r[1], r[2], bool(r[3]), r[4], r[5], r[6], r[7], r[8]) for r in rows}

    def save_stock(self, s: StockProgress) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO stocks VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(run_mode, token) DO UPDATE SET "
                "symbol=excluded.symbol, exchange=excluded.exchange, enabled=excluded.enabled, "
                "quantity=excluded.quantity, completed=excluded.completed, trade_limit=excluded.trade_limit, "
                "status=excluded.status, strategy_version=excluded.strategy_version, updated_at=excluded.updated_at",
                (self.run_mode, s.token, s.symbol, s.exchange, int(s.enabled), s.quantity, s.completed,
                 s.trade_limit, s.status, s.strategy_version, datetime.now().isoformat(timespec="seconds")))

    # ---- journal (async) --------------------------------------------------
    def journal_trade(self, rec: dict) -> None:
        self.sessions.label(rec)
        self._q.put(("trade", rec))

    def record_rejected_signal(self, *, strategy: str, profile: str, token: int, symbol: str, ts: datetime,
                               signal_ts: datetime | None, direction: str, price: float | None, reason: str) -> None:
        signal_ts = signal_ts or ts
        self._q.put(("rejected", (self.run_mode, strategy, profile, token, symbol, ts.isoformat(),
                                  self.sessions.name_at(ts), signal_ts.isoformat(), self.sessions.name_at(signal_ts),
                                  direction, price, reason)))

    def record_setup(self, variant: str, token: int, symbol: str, setup_start: datetime, outcome: str,
                     reasons: list[str] | dict, details: dict, profile: str = "") -> None:
        self._q.put(("setup", (variant, token, symbol, setup_start.isoformat(), setup_start.date().isoformat(),
                               self.run_mode, outcome, json.dumps(reasons, default=str),
                               json.dumps(details, default=str), datetime.now().isoformat(timespec="seconds"),
                               profile)))

    def setup_used(self, profile: str, variant: str, token: int, setup_start: datetime) -> bool:
        """Was this setup already traded, rejected or invalidated? It can't be used again."""
        return bool(self.query("SELECT 1 FROM setups WHERE run_mode=? AND profile=? AND variant=? AND token=? "
                               "AND setup_start=?", (self.run_mode, profile, variant, token, setup_start.isoformat())))

    # ---- open setups and trades (async) --------------------------------------
    def save_open(self, profile: str, variant: str, token: int, state: str | None) -> None:
        """``state`` None removes it."""
        self._q.put(("open", (self.run_mode, profile, variant, token, state)))

    def load_open(self, profile: str) -> dict[tuple[str, int], str]:
        return {(r["variant"], r["token"]): r["state"] for r in self.query(
            "SELECT variant, token, state FROM open_trades WHERE run_mode=? AND profile=?", (self.run_mode, profile))}

    def clear_replay(self) -> None:
        """Remove only replay rows before a new deterministic replay run."""
        with self._lock:
            self._db.execute("DELETE FROM trades WHERE run_mode=?", ("replay",))
            self._db.execute("DELETE FROM setups WHERE run_mode=?", ("replay",))
            self._db.execute("DELETE FROM rejected_signals WHERE run_mode=?", ("replay",))

    def flush(self) -> None:
        """Returns when everything journalled so far is in the file, however long that takes: a
        replay can have tens of thousands of rows waiting, and closing early would lose them."""
        ev = threading.Event()
        self._q.put(("flush", ev))
        while not ev.wait(1) and self._writer.is_alive():
            pass

    def close(self) -> None:
        self.flush()
        with self._lock:
            self._db.close()

    def _run(self) -> None:
        log = logging.getLogger("algotrade.strategy.db")
        while True:
            # Everything waiting goes into one transaction. In trading that is one row, saved at
            # once; in a replay it is many, and a disk sync for each would take longer than the replay.
            batch = [self._q.get()]
            while len(batch) < 500 and not self._q.empty():
                batch.append(self._q.get())
            with self._lock:
                try:
                    self._db.execute("BEGIN")
                    for kind, payload in batch:
                        try:
                            self._write(kind, payload)
                        except Exception:  # the other rows are still saved
                            log.exception("journal write failed")
                    self._db.execute("COMMIT")
                except Exception:  # pragma: no cover
                    log.exception("journal write failed")
                    if self._db.in_transaction:
                        self._db.execute("ROLLBACK")
            for kind, payload in batch:
                if kind == "flush":
                    payload.set()

    def _write(self, kind: str, payload) -> None:
        if kind == "trade":
            if self._cols is None:
                self._cols = [r[1] for r in self._db.execute("PRAGMA table_info(trades)")]
            cols = self._cols
            row = {c: payload.get(c) for c in cols}
            row["details"] = json.dumps(payload.get("details", {}), default=str)
            self._db.execute(f"INSERT OR REPLACE INTO trades({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                             [row[c] for c in cols])
        elif kind == "rejected":
            self._db.execute(f"INSERT INTO rejected_signals VALUES({','.join('?' * len(payload))})", payload)
        elif kind == "setup":
            self._db.execute("INSERT OR REPLACE INTO setups VALUES(?,?,?,?,?,?,?,?,?,?,?)", payload)
        elif kind == "open" and payload[-1] is None:
            self._db.execute("DELETE FROM open_trades WHERE run_mode=? AND profile=? AND variant=? AND token=?",
                             payload[:-1])
        elif kind == "open":
            self._db.execute("INSERT OR REPLACE INTO open_trades VALUES(?,?,?,?,?)", payload)

    # ---- reads (reports, dashboard) ----------------------------------------
    def query(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            cur = self._db.execute(sql, args)
            names = [c[0] for c in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]


def progress_dict(s: StockProgress) -> dict:
    return asdict(s)
