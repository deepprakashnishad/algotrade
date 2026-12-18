"""Kite WebSocket feed and historical warm-up.

The KiteTicker runs on its own (Twisted) thread. Its callbacks only convert
data and put events on the app's queue; all processing happens on the main
event loop.
"""

from __future__ import annotations

import logging
import threading
import time as _time
from datetime import datetime, timedelta
from typing import Callable

from ..clock import Clock, to_ist
from ..models import Candle, Instrument, Tick
from ..timeframes import DAY_MIN, MONTH_MIN, WEEK_MIN
from .candles import SESSION_CLOSE, SESSION_OPEN, bucket_end, resample
from .health import FeedState

log = logging.getLogger("algotrade.feed")

# Kite historical intervals by candle length in minutes, and the longest date range
# one request may cover. Both checked against the live API on 2026-12-17: one day
# over a limit is refused. There is no monthly interval: months are built from days.
KITE_INTERVAL = {
    1: "minute", 2: "2minute", 3: "3minute", 4: "4minute", 5: "5minute", 10: "10minute",
    15: "15minute", 30: "30minute", 60: "60minute", 120: "2hour", 180: "3hour", 240: "4hour",
    1440: "day", 10080: "week",
}
MAX_DAYS = {
    1: 60, 2: 60, 3: 100, 4: 100, 5: 100, 10: 100, 15: 200, 30: 200,
    60: 400, 120: 400, 180: 400, 240: 400, 1440: 2000, 10080: 2000,
}
HISTORY_TIMEFRAMES = frozenset(KITE_INTERVAL) | {MONTH_MIN}
SESSION_MINUTES = 375


def history_days(timeframe: int, candles: int) -> int:
    """Calendar days of history that hold at least ``candles`` completed candles,
    with room for weekends, holidays and today's unfinished candle."""
    if timeframe == MONTH_MIN:
        return candles * 31 + 31
    if timeframe >= WEEK_MIN:
        return candles * 7 + 14
    per_session = 1 if timeframe >= DAY_MIN else -(-SESSION_MINUTES // timeframe)
    sessions = -(-candles // per_session) + 1
    return int(sessions * 1.6) + 5


def fetch_candles(kite, inst: Instrument, timeframe: int, start: datetime, end: datetime, now: datetime,
                  throttle=lambda: None, keep_forming: bool = False) -> list[Candle]:
    """Completed candles between ``start`` and ``end`` at Kite's own interval for
    ``timeframe``, split into requests that respect ``MAX_DAYS``. With
    ``keep_forming`` the candle still forming at ``now`` is returned too, marked
    incomplete."""
    if timeframe not in HISTORY_TIMEFRAMES:
        raise ValueError(f"Kite has no {timeframe}-minute historical interval; use one of {sorted(HISTORY_TIMEFRAMES)}")
    start, end = to_ist(start), to_ist(end)
    if timeframe == MONTH_MIN:
        days = fetch_candles(kite, inst, DAY_MIN, start.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
                             end, now, throttle, keep_forming)
        months = resample(days, MONTH_MIN)
        for m in months:
            m.complete = bucket_end(m.start, MONTH_MIN) <= now
        return [m for m in months if m.complete or keep_forming]
    step = MAX_DAYS[timeframe]
    if timeframe == WEEK_MIN:  # Kite anchors weekly candles on the request's first day
        start -= timedelta(days=start.weekday())
        step -= step % 7
    out: dict[datetime, Candle] = {}
    cur = start
    while cur < end:
        nxt = min(end, cur + timedelta(days=step))
        throttle()
        for r in kite.historical_data(inst.token, cur, nxt, KITE_INTERVAL[timeframe]):
            c = Candle(inst.token, timeframe, to_ist(r["date"]), float(r["open"]), float(r["high"]),
                       float(r["low"]), float(r["close"]), int(r.get("volume") or 0), True)
            if timeframe < DAY_MIN and not SESSION_OPEN <= c.start.time() < SESSION_CLOSE:
                continue  # special evening sessions are not traded
            c.complete = bucket_end(c.start, timeframe) <= now
            if c.complete or keep_forming:
                out[c.start] = c
        cur = nxt
    return [out[k] for k in sorted(out)]


def tick_from_kite(d: dict, recv_ns: int) -> Tick | None:
    ts = d.get("exchange_timestamp") or d.get("last_trade_time")
    if ts is None:
        return None
    depth = d.get("depth") or {}
    bid = depth.get("buy", [{}])[0].get("price") if depth.get("buy") else None
    ask = depth.get("sell", [{}])[0].get("price") if depth.get("sell") else None
    return Tick(
        token=int(d["instrument_token"]),
        ltp=float(d["last_price"]),
        exchange_ts=to_ist(ts),
        recv_mono_ns=recv_ns,
        volume=d.get("volume_traded"),
        bid=bid or None,
        ask=ask or None,
    )


class KiteFeed:
    def __init__(self, api_key: str, access_token: str, clock: Clock,
                 on_ticks: Callable[[list[Tick]], None],
                 on_state: Callable[[FeedState], None],
                 on_order_update: Callable[[dict], None] | None = None):
        from kiteconnect import KiteTicker

        self.clock = clock
        self.kt = KiteTicker(api_key, access_token, reconnect=True, reconnect_max_tries=300,
                             reconnect_max_delay=10)
        self.tokens: set[int] = set()
        self._on_ticks = on_ticks
        self._on_state = on_state
        kt = self.kt
        kt.on_ticks = self._ticks
        kt.on_connect = self._connect
        kt.on_close = lambda ws, code, reason: on_state(FeedState.DISCONNECTED)
        kt.on_error = lambda ws, code, reason: log.error("ticker error %s %s", code, reason)
        kt.on_reconnect = lambda ws, attempts: on_state(FeedState.RECONNECTING)
        kt.on_noreconnect = lambda ws: on_state(FeedState.DISCONNECTED)
        if on_order_update:
            kt.on_order_update = lambda ws, data: on_order_update(data)

    def start(self) -> None:
        self.kt.connect(threaded=True)

    def stop(self) -> None:
        self.kt.close()

    def subscribe(self, tokens: list[int]) -> None:
        new = [t for t in tokens if t not in self.tokens]
        self.tokens.update(new)
        if new and self.kt.is_connected():
            self.kt.subscribe(new)
            self.kt.set_mode(self.kt.MODE_FULL, new)

    def _connect(self, ws, response) -> None:
        if self.tokens:
            toks = list(self.tokens)
            ws.subscribe(toks)
            ws.set_mode(ws.MODE_FULL, toks)
        self._on_state(FeedState.CONNECTED)

    def _ticks(self, ws, ticks: list[dict]) -> None:
        recv = self.clock.monotonic_ns()
        out = [t for t in (tick_from_kite(d, recv) for d in ticks) if t is not None]
        if out:
            self._on_ticks(out)


class HistoricalLoader:
    """Fetches completed candles for warm-up, respecting Kite's 3 req/s limit. The limit is per
    account, so all loaders of the process share it: an opportunity scan can't make the gap
    recovery of live trading fail. One with a longer interval leaves room for the others."""

    _lock = threading.Lock()
    _last_of_all = 0.0

    def __init__(self, kite, min_interval_s: float = 0.35):
        self.kite = kite
        self.min_interval_s = min_interval_s
        self._last = 0.0

    def _throttle(self) -> None:
        shared = HistoricalLoader
        with shared._lock:
            now = _time.monotonic()
            at = max(now, self._last + self.min_interval_s, shared._last_of_all + min(self.min_interval_s, 0.35))
            self._last = shared._last_of_all = at
        if at > now:
            _time.sleep(at - now)

    def load(self, inst: Instrument, timeframe: int, now: datetime, days: int,
             keep_forming: bool = False) -> list[Candle]:
        return self.load_range(inst, timeframe, now - timedelta(days=days), now, now, keep_forming)

    def load_range(self, inst: Instrument, timeframe: int, start: datetime, end: datetime,
                   now: datetime, keep_forming: bool = False) -> list[Candle]:
        return fetch_candles(self.kite, inst, timeframe, start, end, now, self._throttle, keep_forming)


class BackfillWorker:
    """Fetches missed candles off the event loop (one request at a time, within
    Kite's historical-data rate limit) and posts them back to the app."""

    def __init__(self, loader: "HistoricalLoader", instruments: dict, clock: Clock, post):
        import queue
        import threading

        self.loader, self.instruments, self.clock, self.post = loader, instruments, clock, post
        self._q: queue.Queue = queue.Queue()
        self._pending: set = set()
        threading.Thread(target=self._run, name="backfill", daemon=True).start()

    def __call__(self, token: int, tf: int, since, now) -> None:
        if (token, tf) in self._pending or token not in self.instruments:
            return
        self._pending.add((token, tf))
        self._q.put((token, tf, since))

    def _run(self) -> None:
        while True:
            token, tf, since = self._q.get()
            try:
                now = self.clock.now()
                candles = self.loader.load(self.instruments[token], tf, now, days=1 if since else 5)
                if since is not None:
                    candles = [c for c in candles if c.start > since]
                self.post(token, tf, candles)
            except Exception:
                log.exception("backfill %s %sm failed", token, tf)
            finally:
                self._pending.discard((token, tf))
