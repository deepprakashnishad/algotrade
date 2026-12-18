"""Prices for scans, and the opportunity scans started from the dashboard.

Read-only: it downloads candles, keeps their history in ``<data_dir>/history-15m`` (and, for the
scanners, ``history-<timeframe>`` at every other interval they use) and the last result in memory. It knows nothing of orders, positions or strategies. The measuring is in ``opportunity``.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import re
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from time import sleep

from . import opportunity as op
from .clock import IST, Clock
from .config import AppConfig
from .timeframes import DAY_MIN, WEEK_MIN

log = logging.getLogger("algotrade.opportunity")

# The 36 large stocks whose moves the study measured; the chances fit these best.
STUDIED = tuple(
    "ASIANPAINT AXISBANK BAJFINANCE BHARTIARTL BPCL BRITANNIA CIPLA COALINDIA DRREDDY EICHERMOT GRASIM HCLTECH "
    "HDFCBANK HEROMOTOCO HINDALCO HINDUNILVR ICICIBANK INDUSINDBK INFY ITC JSWSTEEL KOTAKBANK LT MARUTI NTPC ONGC "
    "POWERGRID RELIANCE SBIN SUNPHARMA TATASTEEL TCS TITAN ULTRACEMCO UPL WIPRO".split())
MAX_SYMBOLS = 60
MARGIN = 30      # days; the total still fits in three requests of 200 days
MAX_FAILED = 10  # stocks without prices before a scan gives up
# Scanner timeframes fetched at their own interval (15 minutes are the ``days`` every scan has): minutes,
# and the calendar days of history asked for, each within one Kite request (``kite_feed.MAX_DAYS``).
SERIES = {"2m": 2, "5m": 5, "30m": 30, "1h": 60, "4h": 240, "1d": DAY_MIN, "1w": WEEK_MIN}
DEPTH = {"2m": 60, "5m": 100, "30m": 200, "1h": 400, "4h": 400, "1d": 800, "1w": 2000}
# Kite allows 3 requests a second. In market hours some are left to the gap recovery of live trading:
# inside the app all loaders share one limit, so half a second is enough; another process can't know.
PAUSE, PAUSE_IN_APP = 0.35, 0.5


class ScanError(Exception):
    """Something the user can act on, in plain words."""


class ScanBusy(Exception):
    pass


def symbols_from(values) -> list[str]:
    """``RELIANCE`` or ``NSE:RELIANCE`` -> ``NSE:RELIANCE``, without doubles and the index."""
    if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) for v in values):
        raise ValueError("symbols must be a list of names")
    out = []
    for value in values:
        s = value.strip().upper()
        if not s:
            continue
        s = s if ":" in s else f"NSE:{s}"
        if not re.fullmatch(r"NSE:[A-Z0-9&\- ]{1,30}", s):
            raise ValueError(f"{value!r} is not an NSE stock")
        if s != op.INDEX and s not in out:
            out.append(s)
    if not out:
        raise ValueError("choose at least one stock")
    if len(out) > MAX_SYMBOLS:
        raise ValueError(f"at most {MAX_SYMBOLS} stocks at a time")
    return out


def kite_client(cfg: AppConfig):
    from kiteconnect import KiteConnect
    key, token = os.environ.get(cfg.kite_api_key_env), Path(cfg.kite_access_token_file)
    if not key or not token.exists():
        raise ScanError("Not logged in to Kite. Run: python -m algotrade login")
    kite = KiteConnect(api_key=key)
    kite.set_access_token(token.read_text().strip())
    return kite


class Cache:
    """One file per stock with its completed days, so that a scan needs one request per stock."""

    def __init__(self, folder: Path):
        self.folder = folder

    def _file(self, symbol: str) -> Path:
        return self.folder / f"{symbol.removeprefix('NSE:').replace(' ', '_')}.json.gz"

    def read(self, symbol: str) -> tuple[date, dict] | None:
        """(the day the history was asked from, days), or None."""
        try:
            with gzip.open(self._file(symbol), "rt", encoding="utf-8") as fh:
                d = json.load(fh)
            return date.fromisoformat(d["from"]), {k: {int(q): tuple(c) for q, c in v.items()} for k, v in d["days"].items()}
        except (OSError, EOFError, ValueError, KeyError, AttributeError, TypeError):
            return None  # missing or damaged: loaded again

    def write(self, symbol: str, start: date, days: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        new = self._file(symbol).with_suffix(".tmp")
        try:
            with gzip.open(new, "wt", encoding="utf-8", compresslevel=3) as fh:
                json.dump({"from": start.isoformat(), "days": days}, fh)
            os.replace(new, self._file(symbol))
        except OSError:
            log.warning("could not save the history of %s", symbol, exc_info=True)


class SeriesCache(Cache):
    """One file per stock with its completed candles of one interval, (start, end, open, high, low,
    close, volume) with ISO times, oldest first."""

    def read(self, symbol: str) -> tuple[date, list[tuple]] | None:
        try:
            with gzip.open(self._file(symbol), "rt", encoding="utf-8") as fh:
                d = json.load(fh)
            rows = [(str(r[0]), str(r[1]), *map(float, r[2:6]), int(r[6])) for r in d["candles"]]
            return date.fromisoformat(d["from"]), rows
        except (OSError, EOFError, ValueError, KeyError, AttributeError, TypeError, IndexError):
            return None  # missing or damaged: loaded again

    def write(self, symbol: str, start: date, rows: list[tuple]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        new = self._file(symbol).with_suffix(".tmp")
        try:
            with gzip.open(new, "wt", encoding="utf-8", compresslevel=3) as fh:
                json.dump({"from": start.isoformat(), "candles": [list(r[:7]) for r in rows]}, fh)
            os.replace(new, self._file(symbol))
        except OSError:
            log.warning("could not save the history of %s", symbol, exc_info=True)


def _iso(t: datetime) -> str:
    return f"{t.astimezone(IST):%Y-%m-%dT%H:%M:%S}+05:30"


class KitePrices:
    """15-minute candles from Kite, one stock at a time. The long history is downloaded once and
    kept on disk; after that a scan asks only from the last kept day on."""

    def __init__(self, cfg: AppConfig, clock: Clock, client=kite_client, pause_in_market_hours: float = 1.0):
        self.cfg, self.clock, self.client, self.pause = cfg, clock, client, pause_in_market_hours
        self.cache = Cache(Path(cfg.data_dir) / "history-15m")
        self.caches = {tf: SeriesCache(Path(cfg.data_dir) / f"history-{tf}") for tf in SERIES}
        self._listed: tuple[date, dict, list[str]] | None = None

    def _instruments(self, kite) -> tuple[dict, list[str]]:
        """NSE instruments by key, and the stocks with futures (the same that have options). Once a day."""
        from .execution.kite_broker import instrument_from_kite
        today = self.clock.now().date()
        if self._listed is None or self._listed[0] != today:
            nse = kite.instruments("NSE")
            stocks = {r["tradingsymbol"] for r in nse if r["segment"] == "NSE"}  # without the indices
            futures = {r["name"] for r in kite.instruments("NFO") if r["segment"] == "NFO-FUT"}
            self._listed = today, {i.key: i for i in map(instrument_from_kite, nse)}, sorted(f"NSE:{s}" for s in stocks & futures)
        return self._listed[1], self._listed[2]

    def open(self, symbols: list[str] | None, day: date | None = None) -> "Download":
        """``symbols``: None for every stock with futures and options."""
        kite = self.client(self.cfg)
        listed, derivatives = self._instruments(kite)
        symbols = derivatives if symbols is None else symbols
        if not symbols:
            raise ScanError("Kite listed no stocks with futures")
        if missing := [s for s in (op.INDEX, *symbols) if s not in listed]:
            raise ScanError(f"Kite doesn't know: {', '.join(s.removeprefix('NSE:') for s in missing)}")
        return Download(self, kite, listed, symbols, day, derivatives)


class Download:
    def __init__(self, prices: KitePrices, kite, listed: dict, symbols: list[str], day: date | None, derivatives: list[str]):
        from .marketdata.kite_feed import HistoricalLoader
        self.now = now = prices.clock.now()
        open_now = now.weekday() < 5 and time(9) <= now.time() <= time(15, 35)
        self.loader = HistoricalLoader(kite, prices.pause if open_now else PAUSE)
        self.symbols, self.listed, self.cache = symbols, listed, prices.cache
        self.today, self.day = now.date(), day or now.date()
        self.kite, self.clock, self.derivatives = kite, prices.clock, derivatives
        self.caches = getattr(prices, "caches", {})
        self._index_last: dict[str, str] = {}  # timeframe -> start of NIFTY's last completed candle, live runs

    def days(self, symbol: str) -> dict:
        """Candles of one stock until the chosen day, completed ones only."""
        start = self.day - timedelta(days=op.HISTORY_DAYS)
        kept = self.cache.read(symbol)
        if kept and kept[1] and kept[0] <= start:
            since, days = kept
            last = max(days)
            if last >= self.day.isoformat():
                return {d: c for d, c in days.items() if d <= self.day.isoformat()}
            fresh = self._load(symbol, date.fromisoformat(last))
            # After a split or bonus Kite adjusts all past prices: then the last kept day differs.
            if fresh.get(last) == days[last]:
                if any(last < d < self.today.isoformat() for d in fresh):
                    self._keep(symbol, since, {**days, **fresh})
                return self._until({**days, **fresh})
        if self.day == self.today:
            start -= timedelta(days=MARGIN)  # kept as well, so that the last weeks can be looked at again
        days = self._load(symbol, start)
        if self.day == self.today:
            self._keep(symbol, start, days)
        return self._until(days)

    def series(self, symbol: str, tf: str, forming: bool = False) -> list[tuple]:
        """Candles of one stock at the interval of ``tf`` (see ``SERIES``) until the chosen day:
        (start, end, open, high, low, close, volume, done), oldest first, ``done`` once ended at the time of
        the download. With ``forming`` a live run fetches even when only the candle still forming is new.
        Completed past days are kept on disk; later runs ask only from the last kept candle on, and not at
        all when nothing new can have ended. Fetch NIFTY first: on a live run it tells what is new."""
        start = self.day - timedelta(days=DEPTH[tf])
        cache = self.caches[tf]
        kept = cache.read(symbol)
        rows = None
        if kept and kept[1] and kept[0] <= start:
            since, old = kept
            if self._covered(symbol, tf, old, forming):
                rows = [(*r, True) for r in old]
            else:
                fresh = self._fetch(symbol, tf, date.fromisoformat(old[-1][0][:10]))
                same = next((r for r in fresh if r[0] == old[-1][0]), None)
                # After a split or bonus Kite adjusts all past prices: then the last kept candle differs.
                if same is not None and tuple(same[2:7]) == tuple(old[-1][2:7]):
                    rows = [(*r, True) for r in old if r[0] < same[0]] + [r for r in fresh if r[0] >= same[0]]
                    self._keep_series(symbol, tf, since, rows)
        if rows is None:
            if self.day == self.today:
                start -= timedelta(days=MARGIN)  # kept as well, so that the last weeks can be looked at again
            rows = self._fetch(symbol, tf, start)
            if self.day == self.today:
                self._keep_series(symbol, tf, start, rows)
        rows = [r for r in rows if r[0][:10] <= self.day.isoformat()]
        if symbol == op.INDEX and self.day == self.today:
            done = [r for r in rows if r[7]]
            self._index_last[tf] = done[-1][0] if done else ""
        return rows

    def _covered(self, symbol: str, tf: str, rows: list[tuple], forming: bool) -> bool:
        """The kept candles already hold every one that can have ended by the moment of the run."""
        last = rows[-1][0][:10]
        if self.day < self.today:  # until the close of a past day
            if tf == "1w":  # the week of the day only if the day is its Friday
                monday = self.day - timedelta(days=self.day.weekday())
                return last >= (monday if self.day.weekday() == 4 else monday - timedelta(days=7)).isoformat()
            return last >= self.day.isoformat()
        if forming or symbol == op.INDEX or not self._index_last.get(tf):
            return False
        return rows[-1][0] >= self._index_last[tf]

    def _fetch(self, symbol: str, tf: str, start: date) -> list[tuple]:
        from .marketdata.candles import bucket_end
        minutes, zone = SERIES[tf], self.now.tzinfo
        end = min(self.now, datetime.combine(self.day + timedelta(days=1), time(), zone))
        out = []
        for c in self.loader.load_range(self.listed[symbol], minutes, datetime.combine(start, time(), zone), end, self.now,
                                        keep_forming=True):
            if min(c.open, c.high, c.low, c.close) <= 0:
                continue  # bad data
            begin = c.start
            if minutes >= DAY_MIN:  # days from 00:00, weeks from Monday, whatever Kite stamps them with
                begin = datetime.combine(begin.date() - timedelta(days=begin.weekday() if minutes == WEEK_MIN else 0), time(), begin.tzinfo)
            out.append((_iso(begin), _iso(bucket_end(begin, minutes)), c.open, c.high, c.low, c.close, c.volume, c.complete))
        return out

    def _keep_series(self, symbol: str, tf: str, since: date, rows: list[tuple]) -> None:
        """Candles that had ended before today and before the end of what was asked for: a candle that
        goes on past it may hold only part of its data."""
        oldest = self.today - timedelta(days=DEPTH[tf] + MARGIN)
        end = _iso(min(self.now, datetime.combine(self.day + timedelta(days=1), time(), self.now.tzinfo)))
        until = min(end, _iso(datetime.combine(self.today, time(), self.now.tzinfo)))
        past = [r for r in rows if r[7] and r[1] < until and r[0][:10] >= oldest.isoformat()]
        if past:
            self.caches[tf].write(symbol, max(since, oldest), past)

    def quotes(self) -> dict[str, dict]:
        """Live quotes of all stocks by key, in one request for up to 500. Those Kite has none for are left out."""
        out = {}
        for at in range(0, len(self.symbols), 500):
            part = self.symbols[at:at + 500]
            out |= retry(lambda: self.kite.quote(part))
        return out

    def _until(self, days: dict) -> dict:
        return {d: c for d, c in days.items() if d <= self.day.isoformat()}

    def _load(self, symbol: str, start: date) -> dict:
        zone = self.now.tzinfo
        # an earlier day only as far as it is needed, today as far as it has come
        end = min(self.now, datetime.combine(self.day + timedelta(days=1), time(), zone))
        return op.by_day(self.loader.load_range(self.listed[symbol], 15, datetime.combine(start, time(), zone), end, self.now))

    def _keep(self, symbol: str, since: date, days: dict) -> None:
        oldest = self.today - timedelta(days=op.HISTORY_DAYS + MARGIN)
        past = {d: c for d, c in days.items() if oldest.isoformat() <= d < self.today.isoformat()}
        if past:
            self.cache.write(symbol, max(since, oldest), past)


def scan(download: Download, day: date | None = None, progress=lambda done, total: None) -> dict:
    """Every decision time of one day that has passed, ready for display. Stocks are loaded and
    measured one by one, so the candles of 200 stocks are never in memory together."""
    total = len(download.symbols) + 1
    progress(0, total)
    index = download.days(op.INDEX)
    try:
        found, last = op.latest(index, day.isoformat() if day else None)
    except ValueError as exc:
        raise ScanError(f"Nothing to scan: {exc}") from None
    times = [t for t in op.TIMES if t <= last]
    readings, skipped = {t: [] for t in times}, {t: [] for t in times}

    def one(name: str, days: dict) -> None:
        for t in times:
            got, not_judged = op.scan({name: days}, index, found, t)
            readings[t] += got
            skipped[t] += not_judged

    failed = each_stock(download, one, progress)
    return {"date": found, "stocks": len(download.symbols), "failed": failed, "moments": [
        {"at": t, "average_chance": op.BASE[t], "counted": list(op.COUNTED[t]), "skipped": skipped[t],
         "readings": [_row(r) for r in sorted(readings[t], key=op.order)]} for t in times]}


def each_stock(download: Download, use, progress, more=None) -> list[str]:
    """Calls ``use(name, days)`` for every stock and returns those Kite had no prices for. With ``more``,
    ``use(name, days, more(symbol))``: what else a stock needs, loaded with the same care."""
    failed, total = [], len(download.symbols) + 1
    for n, symbol in enumerate(download.symbols, 1):
        progress(n, total)
        name = symbol.removeprefix("NSE:")
        try:
            days = retry(lambda: download.days(symbol))
            extra = retry(lambda: more(symbol)) if more else None
        except ScanError:
            raise
        except Exception as exc:
            if type(exc).__name__ == "TokenException":
                raise
            failed.append(name)
            log.warning("no prices for %s: %s", name, type(exc).__name__)
            if len(failed) > MAX_FAILED:
                raise
            continue
        use(name, days) if more is None else use(name, days, extra)
    progress(total, total)
    return failed


def retry(load):
    """Kite now and then refuses or drops a single request."""
    try:
        return load()
    except Exception as exc:
        if type(exc).__name__ == "TokenException":
            raise
        sleep(1)
        return load()


def _row(r: op.Reading) -> dict:
    return {"symbol": r.symbol, "chance": r.chance, "usual": r.usual, "expected": r.expected, "big_from": op.BIG * r.usual,
            "conditions": r.conditions, "count": r.count, "narrow": r.narrow, "moved": r.further, "was_big": r.big}


class Job:
    """One run at a time, in a thread of its own. The trading loop neither waits for it nor reads it."""

    name = "scan"

    def __init__(self, clock: Clock):
        self.clock = clock
        self._lock = threading.Lock()
        self._stop = False
        self._state: dict = {"status": "idle", "progress": None, "error": None, "result": None}

    def running(self) -> bool:
        return self._state["status"] == "running"

    def day(self, body: dict) -> date | None:
        if not body.get("date"):
            return None
        try:
            day = date.fromisoformat(body["date"])
        except (TypeError, ValueError):
            raise ValueError("date must be YYYY-MM-DD") from None
        if day > self.clock.now().date():
            raise ValueError("date must not be in the future")
        return day

    def begin(self, work) -> None:
        with self._lock:
            if self.running():
                raise ScanBusy("a scan is already running")
            self._state = {**self._state, "status": "running", "progress": {"done": 0, "total": None}, "error": None}
        threading.Thread(target=self._run, args=(work,), name=self.name, daemon=True).start()

    def stop(self) -> None:
        self._stop = True

    def _progress(self, done: int, total: int) -> None:
        if self._stop:
            raise ScanError("stopped")
        self._state = {**self._state, "progress": {"done": done, "total": total}}

    def _run(self, work) -> None:
        try:
            found = {**work(), "scanned_at": self.clock.now().isoformat(timespec="seconds")}
            self._state = {"status": "done", "progress": None, "error": None, "result": found}
        except Exception as exc:
            # the last good result stays, with its own date and time
            self._state = {**self._state, "status": "failed", "progress": None, "error": explain(exc)}


class Scanner(Job):
    name = "opportunity-scan"

    def __init__(self, prices: KitePrices, clock: Clock, watchlist):
        super().__init__(clock)
        self.prices, self.watchlist = prices, watchlist

    def state(self) -> dict:
        return {**self._state, "available": self._available(), "times": list(op.TIMES),
                "lists": {"watchlist": [s.removeprefix("NSE:") for s in self.watchlist() if s != op.INDEX], "studied": list(STUDIED)}}

    def _available(self) -> dict | None:
        """The newest decision time today, by the clock. Holidays aren't known here."""
        now = self.clock.now()
        past = [t for t in op.TIMES if f"{now:%H:%M}" >= t]
        return {"date": now.date().isoformat(), "at": past[-1]} if past and now.weekday() < 5 else None

    def start(self, body: dict) -> dict:
        """``symbols`` left out: every stock with futures and options."""
        symbols = None if body.get("symbols") is None else symbols_from(body["symbols"])
        day = self.day(body)
        self.begin(lambda: scan(self.prices.open(symbols, day), day, self._progress))
        return self.state()


def explain(exc: Exception) -> str:
    if isinstance(exc, ScanError):
        return str(exc)
    log.exception("scan failed", exc_info=exc)
    if type(exc).__name__ == "TokenException":
        return "The Kite login has expired. Run: python -m algotrade login"
    if isinstance(exc, OSError) or type(exc).__module__.startswith("kiteconnect"):  # requests' errors are OSErrors
        return f"Prices could not be loaded from Kite ({type(exc).__name__}). See the log."
    return f"The scan failed ({type(exc).__name__}). See the log."
