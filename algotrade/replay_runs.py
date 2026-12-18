"""Replay runs on disk and the background job that produces one.

Each run has its own folder under ``<data_dir>/replay`` with ``run.json``
(status, settings, progress), ``replay.sqlite`` and the report files. A job is
the ordinary ``python -m algotrade replay`` command in a separate low-priority
process, so a long replay can't slow the trading event loop. Replay only reads
history and fills virtual books; it has no path to a broker.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time as _time
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from .clock import Clock, SystemClock
from .config import SessionConfig
from .marketdata.kite_feed import HISTORY_TIMEFRAMES
from .replay import check_replayable
from .strategy.base import Strategy
from .strategy.instances import replay_instance, selected_profiles
from .timeframes import TradingProfile

FINAL = ("completed", "failed", "cancelled")
STALE_AFTER_S = 300  # a "running" run that hasn't reported for this long has died
SOURCES = ("kite", "csv")


def _stamp() -> str:
    return SystemClock().now().isoformat(timespec="seconds")


def new_run_dir(base: str | Path, profile: str, now: datetime) -> Path:
    stem = f"{now:%Y%m%d-%H%M%S}-{re.sub(r'[^A-Za-z0-9_-]', '_', profile)}"
    for n in range(1, 100):
        path = Path(base) / (stem if n == 1 else f"{stem}-{n}")
        try:
            path.mkdir(parents=True)
            return path
        except FileExistsError:
            continue
    raise RuntimeError("could not create a replay run folder")


class RunRecord:
    """``run.json``: written by the replay process, read by the dashboard."""

    def __init__(self, run_dir: str | Path):
        self.path = Path(run_dir) / "run.json"
        self.meta = read_meta(run_dir) or {}
        self._last_write = 0.0

    def update(self, **changes) -> None:
        self.meta.update(changes, updated_at=_stamp())
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.meta, indent=2, default=str), encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(tmp, self.path)
                break
            except PermissionError:  # Windows: a reader has the file open right now
                if attempt == 19:
                    raise
                _time.sleep(0.05)
        self._last_write = _time.monotonic()

    def progress(self, phase: str, done: int, total: int) -> None:
        if done >= total or _time.monotonic() - self._last_write >= 1.0:
            self.update(progress={"phase": phase, "done": done, "total": total})


def read_meta(run_dir: str | Path) -> dict | None:
    path = Path(run_dir) / "run.json"
    for _ in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (PermissionError, ValueError):
            _time.sleep(0.02)
    return None


def _run_dirs(base: str | Path | None) -> dict[str, Path]:
    """Run id -> folder. Includes results written straight into ``replay`` and
    sibling ``replay*`` folders (older versions, or ``--out``)."""
    if not base:
        return {}
    base = Path(base)
    out: dict[str, Path] = {}
    for d in (*base.glob("*/"), *base.parent.glob(f"{base.name}*/")):
        if (d / "run.json").exists() or (d / "replay.sqlite").exists():
            out.setdefault(d.name, d)
    return out


def find_run(base: str | Path | None, run_id: str) -> Path | None:
    return _run_dirs(base).get(run_id)  # only listed folders, so an id can't escape the data folder


def describe(run_id: str, run_dir: Path) -> dict:
    meta = read_meta(run_dir) or {}
    db = run_dir / "replay.sqlite"
    status = meta.get("status", "unknown")  # folders from before run.json existed
    if status not in (*FINAL, "unknown"):
        age = SystemClock().now() - datetime.fromisoformat(meta["updated_at"])
        if age.total_seconds() > STALE_AFTER_S:
            status = "interrupted"
    created = meta.get("created_at")
    if created is None:
        mtime = (db if db.exists() else run_dir).stat().st_mtime
        created = datetime.fromtimestamp(mtime, SystemClock().now().tzinfo).isoformat(timespec="seconds")
    return {**meta, "id": run_id, "status": status, "created_at": created, "hypothetical": True,
            "data_label": meta.get("data_label", "UNKNOWN"),
            "results_available": db.exists(), "summary_available": (run_dir / "summary.md").exists(),
            "report_files": sorted(p.name for p in run_dir.glob("*.csv"))}


def list_runs(base: str | Path | None) -> list[dict]:
    """Newest first."""
    return sorted((describe(i, d) for i, d in _run_dirs(base).items()),
                  key=lambda r: (r["created_at"], r["id"]), reverse=True)


class ReadOnlyDB:
    """The journal of a finished or still-running replay."""

    def __init__(self, path: Path):
        self._db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)

    def query(self, sql: str, args: tuple = ()) -> list[dict]:
        cur = self._db.execute(sql, args)
        names = [c[0] for c in cur.description or ()]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    def close(self) -> None:
        self._db.close()


@contextmanager
def open_results(run_dir: Path):
    db = ReadOnlyDB(run_dir / "replay.sqlite")
    try:
        yield db
    finally:
        db.close()


class JobConflict(RuntimeError):
    """The request is valid but can't be done right now."""


class ReplayJobs:
    """Runs at most one replay process at a time."""

    def __init__(self, base: str | Path, config_path: str | Path, profiles: dict[str, TradingProfile],
                 variants: list[str], session: SessionConfig, clock: Clock, command: list[str] | None = None,
                 strategies: dict[str, tuple[dict, type[Strategy]]] | None = None):
        """``strategies``: config entry and class by name. The first is the default."""
        self.base = Path(base)
        self.config_path = str(Path(config_path).resolve())
        self.profiles = profiles
        self.variants = variants  # of MTF_ADX_PULLBACK
        self.strategies = strategies or {}
        self.session = session
        self.clock = clock
        self.command = command or [sys.executable, "-m", "algotrade", "replay"]
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._run_id: str | None = None

    # ---- validation ----------------------------------------------------
    def _parse(self, body: dict) -> tuple[list[str], dict]:
        known = {"strategy", "timeframe", "source", "from", "to", "csv_dir", "synthetic", "profile", "variants", "oos",
                 "compare_sessions"}
        unknown = sorted(set(body) - known)
        if unknown:
            raise ValueError(f"unknown fields {unknown}; use {sorted(known)}")
        source = body.get("source", "kite")
        if source not in SOURCES:
            raise ValueError(f"source must be one of {list(SOURCES)}")
        strategy, timeframe = body.get("strategy", next(iter(self.strategies), None)), body.get("timeframe")
        if strategy is not None and (not isinstance(strategy, str) or strategy not in self.strategies):
            raise ValueError(f"strategy must be one of {list(self.strategies)}")
        if timeframe is not None and not isinstance(timeframe, str):
            raise ValueError("timeframe must be text, for example 15m")
        name = body.get("profile", "scalping" if strategy is None
                        else selected_profiles(self.strategies[strategy][0].get("params", {}))[0])
        if not isinstance(name, str) or name not in self.profiles:
            raise ValueError(f"profile must be one of {sorted(self.profiles)}")
        has_variants = True
        if strategy is None:
            check_replayable(self.profiles[name])
        else:
            entry, klass = self.strategies[strategy]
            has_variants = klass.own_journal
            for role, tf in replay_instance(entry, klass, self.profiles, name, timeframe).timeframes.items():
                if tf.minutes not in HISTORY_TIMEFRAMES:
                    raise ValueError(f"Kite has no {tf} history for {role}")
        oos = body.get("oos", 0.3)
        if isinstance(oos, bool) or not isinstance(oos, (int, float)) or not 0 <= oos < 1:
            raise ValueError("oos must be a number from 0 up to (not including) 1")
        args = [f"--profile={name}", f"--oos={oos}"]
        meta = {"source": source, "profile": name, "oos": oos}
        if strategy is not None:
            args.append(f"--strategy={strategy}")
            meta["strategy"] = strategy
        if timeframe:
            args.append(f"--timeframe={timeframe}")
        variants = body.get("variants")
        if variants is not None and not has_variants:
            if variants != ["V0"]:
                raise ValueError(f"{strategy} has no shadow variants")
        elif variants is not None:
            if not isinstance(variants, list) or not variants or not all(v in self.variants for v in variants):
                raise ValueError(f"variants must be a non-empty list from {self.variants}")
            args.append(f"--variants={','.join(variants)}")
        compare = body.get("compare_sessions", False)
        if not isinstance(compare, bool):
            raise ValueError("compare_sessions must be true or false")
        if compare:
            args.append("--compare-sessions")
        synthetic = body.get("synthetic", False)
        if not isinstance(synthetic, bool):
            raise ValueError("synthetic must be true or false")
        if source == "kite":
            if synthetic or body.get("csv_dir"):
                raise ValueError("csv_dir and synthetic only apply to source csv")
            try:
                first, last = date.fromisoformat(body["from"]), date.fromisoformat(body["to"])
            except (KeyError, TypeError, ValueError):
                raise ValueError("from and to are required as YYYY-MM-DD") from None
            if first > last:
                raise ValueError("from must not be after to")
            if first > self.clock.now().date():
                raise ValueError("from must not be in the future")
            args += [f"--from={first}", f"--to={last}"]
            meta.update({"from": str(first), "to": str(last), "data_label": "REAL"})
        else:
            if body.get("from") or body.get("to"):
                raise ValueError("from and to only apply to source kite")
            folder = body.get("csv_dir")
            if not isinstance(folder, str) or not folder or not any(Path(folder).glob("*.csv")):
                raise ValueError("csv_dir must be a folder containing <SYMBOL>.csv files")
            folder = str(Path(folder).resolve())
            args.append(f"--csv-dir={folder}")
            if synthetic:
                args.append("--synthetic")
            meta.update(csv_dir=folder, data_label="SYNTHETIC" if synthetic else "CSV_UNVERIFIED")
        return args, meta

    def _market_open(self) -> bool:
        return self.session.is_open(self.clock.now())

    # ---- control -------------------------------------------------------
    def start(self, body: dict) -> dict:
        args, meta = self._parse(body)
        if meta["source"] == "kite" and self._market_open():
            raise JobConflict("Kite history downloads are blocked during market hours: they share the "
                              "rate limit that live gap recovery needs")
        with self._lock:
            self._refresh()
            if self._proc is not None:
                raise JobConflict(f"replay {self._run_id} is still running")
            run_dir = new_run_dir(self.base, meta["profile"], self.clock.now())
            record = RunRecord(run_dir)
            record.update(status="queued", created_at=_stamp(), **meta)
            flags = 0
            if sys.platform == "win32":
                flags = (subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW
                         | subprocess.CREATE_NEW_PROCESS_GROUP)
            try:
                with open(run_dir / "replay.log", "wb") as out:
                    self._proc = subprocess.Popen(
                        [*self.command, f"--config={self.config_path}", f"--out={run_dir}", *args],
                        stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, creationflags=flags)
            except OSError as exc:
                record.update(status="failed", error=str(exc))
                raise
            self._run_id = run_dir.name
            return describe(run_dir.name, run_dir)

    def cancel(self, run_id: str) -> dict:
        with self._lock:
            self._refresh()
            if self._proc is None or self._run_id != run_id:
                raise JobConflict(f"replay {run_id} was not started here or is no longer running")
            self._proc.terminate()
            self._proc.wait(10)
            self._proc, self._run_id = None, None
            run_dir = self.base / run_id
            if (read_meta(run_dir) or {}).get("status") not in FINAL:
                RunRecord(run_dir).update(status="cancelled")
            return describe(run_id, run_dir)

    def running(self) -> str | None:
        with self._lock:
            self._refresh()
            return self._run_id

    def stop(self) -> None:
        run_id = self.running()
        if run_id:
            try:
                self.cancel(run_id)
            except JobConflict:
                pass  # it finished in the meantime

    def _refresh(self) -> None:
        """Forget a finished process; a crash it couldn't report becomes ``failed``."""
        if self._proc is None or self._proc.poll() is None:
            return
        run_dir = self.base / self._run_id
        if (read_meta(run_dir) or {}).get("status") not in FINAL:
            lines = (run_dir / "replay.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
            RunRecord(run_dir).update(
                status="failed", error=lines[-1] if lines else f"exit code {self._proc.returncode}")
        self._proc, self._run_id = None, None
