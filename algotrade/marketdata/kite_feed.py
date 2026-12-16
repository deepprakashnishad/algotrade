"""Kite WebSocket feed and historical warm-up.

The KiteTicker runs on its own (Twisted) thread. Its callbacks only convert
data and put events on the app's queue; all processing happens on the main
event loop.
"""

from __future__ import annotations

import logging
import time as _time
from datetime import datetime, timedelta
from typing import Callable

from ..clock import Clock, to_ist
from ..models import Candle, Instrument, Tick
from .candles import resample
from .health import FeedState

log = logging.getLogger("algotrade.feed")

# Kite historical intervals. There is no 2-minute interval: build it from 1-minute.
KITE_INTERVAL = {1: "minute", 3: "3minute", 5: "5minute", 15: "15minute", 30: "30minute"}
# Max days per request for intraday intervals (Kite limits: minute=60 days, others more).
MAX_DAYS = {1: 60, 3: 100, 5: 100, 15: 200, 30: 200}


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
    """Fetches completed candles for warm-up, respecting Kite's 3 req/s limit."""

    def __init__(self, kite, min_interval_s: float = 0.35):
        self.kite = kite
        self.min_interval_s = min_interval_s
        self._last = 0.0

    def _throttle(self) -> None:
        wait = self._last + self.min_interval_s - _time.monotonic()
        if wait > 0:
            _time.sleep(wait)
        self._last = _time.monotonic()

    def load(self, inst: Instrument, timeframe: int, now: datetime, days: int) -> list[Candle]:
        base_tf = 1 if timeframe == 2 else timeframe
        days = min(days, MAX_DAYS[base_tf])
        self._throttle()
        rows = self.kite.historical_data(inst.token, now - timedelta(days=days), now, KITE_INTERVAL[base_tf])
        candles = [
            Candle(inst.token, base_tf, to_ist(r["date"]), float(r["open"]), float(r["high"]), float(r["low"]),
                   float(r["close"]), int(r.get("volume") or 0), complete=True)
            for r in rows
        ]
        for c in candles:
            c.complete = c.end <= now
        if timeframe == 2:
            candles = [c for c in resample(candles, 2) if c.complete]
        return candles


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
