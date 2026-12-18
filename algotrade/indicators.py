"""Incremental technical indicators computed on COMPLETED candles only.

Definitions (J. Welles Wilder, "New Concepts in Technical Trading Systems", 1978),
matching TA-Lib's ADX / PLUS_DI / MINUS_DI / ATR (verified in tests):

- TR_t   = max(H_t - L_t, |H_t - C_{t-1}|, |L_t - C_{t-1}|)
- +DM_t  = H_t - H_{t-1} if that is > (L_{t-1} - L_t) and > 0, else 0
- -DM_t  = L_{t-1} - L_t if that is > (H_t - H_{t-1}) and > 0, else 0
- Wilder smoothing of a sum: seeded with the sum of the first n-1 values, then
  S_t = S_{t-1} - S_{t-1}/n + x_t from the n-th value on (TA-Lib's convention)
- +DI = 100 * S(+DM) / S(TR),  -DI = 100 * S(-DM) / S(TR)
- DX  = 100 * |+DI - -DI| / (+DI + -DI)
- ADX: first value = mean of the first n DX values; then ADX_t = (ADX_{t-1}*(n-1) + DX_t)/n
- ATR: first value = mean of the first n TR values; then ATR_t = (ATR_{t-1}*(n-1) + TR_t)/n

The first candle only seeds the previous high/low/close. With n=14, +DI/-DI/ATR
are available from the 15th candle and ADX from the 28th. Wilder smoothing has a
long memory, so warm up with far more candles than that (see ``min_warmup``).

Session VWAP uses typical price (H+L+C)/3 weighted by volume and resets on each
new trading date.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime

from .codec import saved
from .models import Candle


class SMA:
    def __init__(self, n: int):
        self.n = n
        self._q: deque[float] = deque(maxlen=n)
        self._sum = 0.0

    def update(self, x: float) -> float | None:
        if len(self._q) == self.n:
            self._sum -= self._q[0]
        self._q.append(x)
        self._sum += x
        return self._sum / self.n if len(self._q) == self.n else None


class RSI:
    """Wilder's RSI of closes, as in TA-Lib: the first average gain and loss are the mean of the
    first n changes, then A_t = (A_{t-1}*(n-1) + x_t)/n. Available from candle n+1. Without
    any movement it is 50."""

    def __init__(self, n: int = 14):
        self.n = n
        self._prev: float | None = None
        self._count = 0
        self._gain = self._loss = 0.0

    def update(self, close: float) -> float | None:
        prev, self._prev = self._prev, close
        if prev is None:
            return None
        up, down = max(close - prev, 0.0), max(prev - close, 0.0)
        self._count += 1
        if self._count <= self.n:
            self._gain += up / self.n
            self._loss += down / self.n
            if self._count < self.n:
                return None
        else:
            self._gain = (self._gain * (self.n - 1) + up) / self.n
            self._loss = (self._loss * (self.n - 1) + down) / self.n
        total = self._gain + self._loss
        return 100.0 * self._gain / total if total > 0 else 50.0


class WilderDMI:
    """ADX, +DI, -DI and ATR with Wilder smoothing."""

    def __init__(self, n: int = 14):
        self.n = n
        self._prev: tuple[float, float, float] | None = None  # high, low, close
        self._count = 0  # number of TR/DM samples seen
        self._tr_s = self._pdm_s = self._mdm_s = 0.0
        self._atr: float | None = None
        self._dx: list[float] = []
        self._adx: float | None = None
        self._atr_seed = 0.0

    def update(self, h: float, l: float, c: float) -> tuple[float | None, float | None, float | None, float | None]:
        """Returns (adx, plus_di, minus_di, atr) after this candle; None until available."""
        if self._prev is None:
            self._prev = (h, l, c)
            return None, None, None, None
        ph, pl, pc = self._prev
        self._prev = (h, l, c)
        tr = max(h - l, abs(h - pc), abs(l - pc))
        up, down = h - ph, pl - l
        pdm = up if up > down and up > 0 else 0.0
        mdm = down if down > up and down > 0 else 0.0
        n = self.n
        self._count += 1
        if self._count < n:
            self._tr_s += tr
            self._pdm_s += pdm
            self._mdm_s += mdm
            self._atr_seed += tr
            return None, None, None, None
        # Seed = sum of the first n-1 values, then Wilder-smoothed from the n-th
        # value on (TA-Lib's convention; identical in the limit).
        self._tr_s = self._tr_s - self._tr_s / n + tr
        self._pdm_s = self._pdm_s - self._pdm_s / n + pdm
        self._mdm_s = self._mdm_s - self._mdm_s / n + mdm
        if self._atr is None:
            self._atr = (self._atr_seed + tr) / n
        else:
            self._atr = (self._atr * (n - 1) + tr) / n
        if self._tr_s > 0:
            pdi = 100.0 * self._pdm_s / self._tr_s
            mdi = 100.0 * self._mdm_s / self._tr_s
        else:
            pdi = mdi = 0.0
        dx = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
        if self._adx is None:
            self._dx.append(dx)
            if len(self._dx) == n:
                self._adx = sum(self._dx) / n
        else:
            self._adx = (self._adx * (n - 1) + dx) / n
        return self._adx, pdi, mdi, self._atr


class SessionVWAP:
    def __init__(self):
        self._day = None
        self._pv = 0.0
        self._v = 0.0

    def update(self, c: Candle) -> float | None:
        day = c.start.date()
        if day != self._day:
            self._day, self._pv, self._v = day, 0.0, 0.0
        tp = (c.high + c.low + c.close) / 3.0
        self._pv += tp * c.volume
        self._v += c.volume
        return self._pv / self._v if self._v > 0 else None


@saved
@dataclass(frozen=True)
class Snapshot:
    """Indicator values as of the close of one completed candle."""

    start: datetime
    timeframe: int
    open: float
    high: float
    low: float
    close: float
    volume: int
    sma20: float | None = None
    sma200: float | None = None
    adx: float | None = None
    plus_di: float | None = None
    minus_di: float | None = None
    atr: float | None = None
    vwap: float | None = None
    vol_sma20: float | None = None

    @property
    def bearish(self) -> bool:
        return self.close < self.open

    @property
    def bullish(self) -> bool:
        return self.close > self.open

    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    def as_dict(self) -> dict:
        return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in self.__dict__.items()}


@dataclass
class IndicatorSeries:
    """All indicators for one instrument and timeframe, updated per completed candle."""

    timeframe: int
    dmi_period: int = 14
    sma_fast: int = 20
    sma_slow: int = 200
    vol_period: int = 20
    history: int = 400
    snapshots: deque = field(default_factory=deque)

    def __post_init__(self):
        self._fast = SMA(self.sma_fast)
        self._slow = SMA(self.sma_slow)
        self._dmi = WilderDMI(self.dmi_period)
        self._vwap = SessionVWAP()
        self._vol = SMA(self.vol_period)
        self.snapshots = deque(maxlen=self.history)
        self.count = 0

    def update(self, c: Candle) -> Snapshot | None:
        """Feed the next completed candle. Out-of-order or duplicate candles are ignored."""
        if not c.complete or c.timeframe != self.timeframe:
            return None
        if self.snapshots and c.start <= self.snapshots[-1].start:
            return None
        adx, pdi, mdi, atr = self._dmi.update(c.high, c.low, c.close)
        s = Snapshot(c.start, c.timeframe, c.open, c.high, c.low, c.close, c.volume,
                     self._fast.update(c.close), self._slow.update(c.close), adx, pdi, mdi, atr,
                     self._vwap.update(c), self._vol.update(float(c.volume)))
        self.snapshots.append(s)
        self.count += 1
        return s

    def last(self, k: int = 1) -> list[Snapshot]:
        """The last ``k`` snapshots, oldest first."""
        if k <= 0:
            return []
        return list(self.snapshots)[-k:]

    @property
    def latest(self) -> Snapshot | None:
        return self.snapshots[-1] if self.snapshots else None

    @property
    def previous(self) -> Snapshot | None:
        return self.snapshots[-2] if len(self.snapshots) >= 2 else None


def min_warmup(period: int = 14, slow_sma: int = 200) -> int:
    """Candles needed before values are trustworthy. Wilder smoothing needs roughly
    10x the period to forget its seed; SMA 200 needs 200 candles."""
    return max(slow_sma, 10 * period)
