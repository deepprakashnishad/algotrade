"""SQLite persistence for daily risk state and the trade journal.

Risk counters must survive restarts, so they are written as they change. To
keep disk I/O off the order path, writes go through a background thread;
kill-switch writes are synchronous because they must never be lost.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_state (
    day TEXT PRIMARY KEY,
    trades INTEGER NOT NULL DEFAULT 0,
    realized REAL NOT NULL DEFAULT 0,
    charges REAL NOT NULL DEFAULT 0,
    last_entry_ts REAL,
    last_exit_ts REAL,
    kill INTEGER NOT NULL DEFAULT 0,
    kill_reason TEXT,
    limits_json TEXT
);
CREATE TABLE IF NOT EXISTS trades (
    trade_id TEXT, day TEXT, strategy TEXT, instrument TEXT, side TEXT, qty INTEGER,
    entry_price REAL, exit_price REAL, entry_time TEXT, exit_time TEXT,
    gross_pnl REAL, charges REAL, net_pnl REAL, exit_reason TEXT, slippage REAL,
    PRIMARY KEY (day, trade_id)
);
"""


@dataclass
class DailyState:
    day: str
    trades: int = 0
    realized: float = 0.0
    charges: float = 0.0
    last_entry_ts: float | None = None
    last_exit_ts: float | None = None
    kill: bool = False
    kill_reason: str | None = None
    limits: dict = field(default_factory=dict)


class RiskStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._q: queue.Queue = queue.Queue()
        self._worker = threading.Thread(target=self._run, name="risk-store", daemon=True)
        self._worker.start()

    # ---- reads (startup only) ---------------------------------------------
    def load(self, day: str) -> DailyState:
        with self._lock:
            row = self._db.execute(
                "SELECT day, trades, realized, charges, last_entry_ts, last_exit_ts, kill, kill_reason, limits_json "
                "FROM daily_state WHERE day=?", (day,)).fetchone()
        if not row:
            return DailyState(day)
        return DailyState(row[0], row[1], row[2], row[3], row[4], row[5], bool(row[6]), row[7],
                          json.loads(row[8]) if row[8] else {})

    def trades(self, day: str) -> list[dict]:
        with self._lock:
            cur = self._db.execute("SELECT * FROM trades WHERE day=? ORDER BY exit_time", (day,))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    # ---- writes -----------------------------------------------------------
    def save(self, s: DailyState, sync: bool = False) -> None:
        snapshot = DailyState(**asdict(s))
        if sync:
            self._write_state(snapshot)
        else:
            self._q.put(("state", snapshot))

    def journal(self, day: str, rec) -> None:
        self._q.put(("trade", (day, rec)))

    def flush(self) -> None:
        done = threading.Event()
        self._q.put(("flush", done))
        done.wait(timeout=10)

    def close(self) -> None:
        self.flush()
        with self._lock:
            self._db.close()

    def _write_state(self, s: DailyState) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO daily_state(day,trades,realized,charges,last_entry_ts,last_exit_ts,kill,kill_reason,limits_json) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET trades=excluded.trades, "
                "realized=excluded.realized, charges=excluded.charges, last_entry_ts=excluded.last_entry_ts, "
                "last_exit_ts=excluded.last_exit_ts, kill=excluded.kill, kill_reason=excluded.kill_reason, "
                "limits_json=excluded.limits_json",
                (s.day, s.trades, s.realized, s.charges, s.last_entry_ts, s.last_exit_ts, int(s.kill),
                 s.kill_reason, json.dumps(s.limits)),
            )

    def _write_trade(self, day: str, r) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r.trade_id, day, r.strategy, r.instrument, r.side.value, r.qty, r.entry_price, r.exit_price,
                 r.entry_time.isoformat(), r.exit_time.isoformat(), r.gross_pnl, r.charges, r.net_pnl,
                 r.exit_reason, r.slippage),
            )

    def _run(self) -> None:
        while True:
            kind, payload = self._q.get()
            try:
                if kind == "state":
                    self._write_state(payload)
                elif kind == "trade":
                    self._write_trade(*payload)
                elif kind == "flush":
                    payload.set()
            except Exception:  # pragma: no cover - logged, never crash the writer
                import logging
                logging.getLogger("algotrade.risk").exception("risk store write failed")
