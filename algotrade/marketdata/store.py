"""In-memory market data: latest ticks, completed candles and forming candles
for every subscribed instrument and timeframe. No disk I/O on the tick path."""

from __future__ import annotations

from collections import deque
from datetime import datetime, time

from ..models import Candle, Instrument, Tick
from .candles import BuildResult, CandleBuilder, GapEvent
from .health import FeedHealth


class MarketDataStore:
    def __init__(
        self,
        health: FeedHealth | None = None,
        history: int = 500,
        session_open: time = time(9, 15),
        session_close: time = time(15, 30),
    ):
        self.health = health or FeedHealth()
        self.history = history
        self.session_open = session_open
        self.session_close = session_close
        self.instruments: dict[int, Instrument] = {}
        self.ticks: dict[int, Tick] = {}
        self._builders: dict[int, dict[int, CandleBuilder]] = {}
        self._candles: dict[tuple[int, int], deque[Candle]] = {}

    # ---- registration -------------------------------------------------
    def add_instrument(self, inst: Instrument, timeframes: list[int] | tuple[int, ...] = ()) -> None:
        self.instruments[inst.token] = inst
        b = self._builders.setdefault(inst.token, {})
        for tf in timeframes:
            if tf not in b:
                b[tf] = CandleBuilder(inst.token, tf, self.session_open, self.session_close)
                self._candles[(inst.token, tf)] = deque(maxlen=self.history)
        self.health.watch(inst.token)

    def timeframes(self, token: int) -> list[int]:
        return sorted(self._builders.get(token, {}))

    # ---- history warm-up ------------------------------------------------
    def preload(self, token: int, timeframe: int, candles: list[Candle], now: datetime) -> int:
        """Load historical candles. Candles still forming at ``now`` are dropped
        (Kite returns the current partial candle), so only completed history is kept."""
        dq = self._candles[(token, timeframe)]
        done = sorted((c for c in candles if c.end <= now), key=lambda c: c.start)
        for c in done:
            c.complete = True
            if dq and c.start <= dq[-1].start:
                continue
            dq.append(c)
        if dq:
            self._builders[token][timeframe].seed(dq[-1])
        return len(done)

    # ---- live updates ---------------------------------------------------
    def on_tick(self, tick: Tick) -> tuple[list[Candle], list[GapEvent]]:
        self.ticks[tick.token] = tick
        self.health.on_tick(tick.token, tick.recv_mono_ns)
        completed: list[Candle] = []
        gaps: list[GapEvent] = []
        for b in self._builders.get(tick.token, {}).values():
            self._absorb(b.on_tick(tick), completed, gaps)
        return completed, gaps

    def close_due(self, now: datetime) -> tuple[list[Candle], list[GapEvent]]:
        completed: list[Candle] = []
        gaps: list[GapEvent] = []
        for builders in self._builders.values():
            for b in builders.values():
                self._absorb(b.close_due(now), completed, gaps)
        return completed, gaps

    def _absorb(self, res: BuildResult, completed: list[Candle], gaps: list[GapEvent]) -> None:
        for c in res.completed:
            self._candles[(c.token, c.timeframe)].append(c)
            completed.append(c)
        for g in res.gaps:
            self.health.record_gap(g.token, g.timeframe, g.missing_starts)
            gaps.append(g)

    # ---- read API (used by strategies via StrategyContext) ---------------
    def candles(self, token: int, timeframe: int, n: int | None = None, include_forming: bool = False) -> list[Candle]:
        dq = self._candles.get((token, timeframe))
        if dq is None:
            raise KeyError(f"timeframe {timeframe} not subscribed for token {token}")
        out = list(dq) if n is None else list(dq)[-n:] if n > 0 else []
        if include_forming:
            f = self.forming(token, timeframe)
            if f is not None:
                out.append(f)
                if n is not None and len(out) > n:
                    out = out[-n:]
        return out

    def forming(self, token: int, timeframe: int) -> Candle | None:
        b = self._builders.get(token, {}).get(timeframe)
        return b.forming.copy() if b and b.forming else None

    def ltp(self, token: int) -> float | None:
        t = self.ticks.get(token)
        return t.ltp if t else None
