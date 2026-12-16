"""Strategy persistence (SQLite): per-stock testing progress, the trade journal
(real, shadow and replay trades), and setup outcomes including rejections.

Journal writes are queued to a background thread so they never block the tick
path. Stock-progress writes are synchronous: trade counts must not be lost.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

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
    run_mode TEXT, token INTEGER, symbol TEXT, trading_date TEXT, signal_ts TEXT, entry_ts TEXT, exit_ts TEXT,
    entry_mode TEXT, exit_mode TEXT, qty INTEGER, theoretical_entry REAL, entry_price REAL, exit_price REAL,
    initial_stop REAL, final_stop REAL, initial_risk REAL, gross_pnl REAL, charges REAL, net_pnl REAL,
    gross_r REAL, net_r REAL, mfe_r REAL, mae_r REAL, exit_reason TEXT, duration_s REAL,
    reached_1r INTEGER, reached_2r INTEGER, reached_3r INTEGER, reached_4r INTEGER, reached_5r INTEGER,
    entry_slippage REAL, exit_slippage REAL, ambiguous INTEGER DEFAULT 0, details TEXT
);
CREATE INDEX IF NOT EXISTS trades_variant ON trades(mode, variant);
CREATE TABLE IF NOT EXISTS setups (
    variant TEXT, token INTEGER, symbol TEXT, setup_start TEXT, trading_date TEXT, run_mode TEXT,
    outcome TEXT, reasons TEXT, details TEXT, updated_at TEXT,
    PRIMARY KEY (run_mode, variant, token, setup_start)
);
"""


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
    def __init__(self, path: str | Path, run_mode: str):
        self.path = str(path)
        self.run_mode = run_mode
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._q: queue.Queue = queue.Queue()
        threading.Thread(target=self._run, name="strategy-db", daemon=True).start()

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
        self._q.put(("trade", rec))

    def record_setup(self, variant: str, token: int, symbol: str, setup_start: datetime, outcome: str,
                     reasons: list[str] | dict, details: dict) -> None:
        self._q.put(("setup", (variant, token, symbol, setup_start.isoformat(), setup_start.date().isoformat(),
                               self.run_mode, outcome, json.dumps(reasons, default=str),
                               json.dumps(details, default=str), datetime.now().isoformat(timespec="seconds"))))

    def flush(self) -> None:
        ev = threading.Event()
        self._q.put(("flush", ev))
        ev.wait(10)

    def close(self) -> None:
        self.flush()
        with self._lock:
            self._db.close()

    def _run(self) -> None:
        cols = None
        while True:
            kind, payload = self._q.get()
            try:
                with self._lock:
                    if kind == "trade":
                        if cols is None:
                            cols = [r[1] for r in self._db.execute("PRAGMA table_info(trades)")]
                        row = {c: payload.get(c) for c in cols}
                        row["details"] = json.dumps(payload.get("details", {}), default=str)
                        self._db.execute(
                            f"INSERT OR REPLACE INTO trades({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                            [row[c] for c in cols])
                    elif kind == "setup":
                        self._db.execute("INSERT OR REPLACE INTO setups VALUES(?,?,?,?,?,?,?,?,?,?)", payload)
                    elif kind == "flush":
                        payload.set()
            except Exception:  # pragma: no cover
                import logging
                logging.getLogger("algotrade.strategy.db").exception("journal write failed")

    # ---- reads (reports, dashboard) ----------------------------------------
    def query(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            cur = self._db.execute(sql, args)
            names = [c[0] for c in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]


def progress_dict(s: StockProgress) -> dict:
    return asdict(s)
