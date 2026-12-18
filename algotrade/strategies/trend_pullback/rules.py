"""The questions trend-pullback-v1 asks about one timeframe or three, as pure functions over
completed candles: regime, trend, momentum and ADX confirmation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime

from ...indicators import RSI, SMA, WilderDMI
from ...marketdata.candles import candle_end
from ...models import Candle
from .params import TrendPullbackParams
from .structure import Swings

BULLISH, BEARISH = "BULLISH_TRENDING", "BEARISH_TRENDING"
RANGE, TRANSITION, NO_DATA = "RANGE_BOUND", "TRANSITIONING", "INSUFFICIENT_DATA"
REGIMES = (BULLISH, BEARISH, RANGE, TRANSITION, NO_DATA)
ROLES = ("TREND", "PULLBACK", "EXECUTION")


@dataclass(frozen=True)
class Bar:
    """A completed candle with the indicator values at its close."""

    start: datetime
    end: datetime
    open: float
    high: float
    low: float
    close: float
    sma: float | None = None
    rsi: float | None = None
    adx: float | None = None
    pdi: float | None = None
    mdi: float | None = None
    atr: float | None = None

    def worst(self, sign: int) -> float:
        return self.low if sign > 0 else self.high

    def best(self, sign: int) -> float:
        return self.high if sign > 0 else self.low


class Frame:
    """Indicators and swings of one instrument on one timeframe."""

    def __init__(self, p: TrendPullbackParams, need: int = 0, keep: int = 300):
        ip = p.indicators
        self.need = need  # candles before its values count
        self.stale = False  # candles are missing
        self.count = 0
        self.bars: deque[Bar] = deque(maxlen=keep)
        self.swings = Swings(p.structure.pivot_left_bars, p.structure.pivot_right_bars)
        self._sma, self._rsi, self._dmi = SMA(ip.sma), RSI(ip.rsi), WilderDMI(ip.adx)

    def update(self, c: Candle) -> Bar | None:
        if self.bars and c.start <= self.bars[-1].start:
            return None
        adx, pdi, mdi, atr = self._dmi.update(c.high, c.low, c.close)
        bar = Bar(c.start, candle_end(c), c.open, c.high, c.low, c.close, self._sma.update(c.close),
                  self._rsi.update(c.close), adx, pdi, mdi, atr)
        self.bars.append(bar)
        self.count += 1
        self.swings.update(bar)
        return bar

    @property
    def last(self) -> Bar:
        return self.bars[-1]

    def ago(self, n: int) -> Bar | None:
        return self.bars[-1 - n] if len(self.bars) > n else None

    @property
    def ready(self) -> bool:
        return not self.stale and bool(self.bars) and self.count >= self.need


def change(frame: Frame, name: str, n: int) -> float | None:
    """A value now minus ``n`` completed candles ago."""
    then = frame.ago(n)
    if then is None or getattr(then, name) is None or getattr(frame.last, name) is None:
        return None
    return getattr(frame.last, name) - getattr(then, name)


def di_crossovers(frame: Frame, lookback: int) -> int | None:
    """How often DI+ and DI- changed places over the last ``lookback`` candles."""
    bars = list(frame.bars)[-lookback - 1:]
    if len(bars) <= lookback or any(b.pdi is None for b in bars):
        return None
    signs = [(b.pdi > b.mdi) - (b.pdi < b.mdi) for b in bars]
    signs = [s for s in signs if s]  # equal values are no side of their own
    return sum(a != b for a, b in zip(signs, signs[1:]))


def features(frame: Frame, p: TrendPullbackParams) -> dict:
    """Everything the rules look at on one timeframe, for the rules and for research."""
    b = frame.last if frame.bars else None
    if b is None:
        return {}
    slope = change(frame, "sma", p.trend.sma_slope_lookback)
    sep = None if b.pdi is None else abs(b.pdi - b.mdi)
    return {
        "at": b.end.isoformat(), "close": b.close, "sma": b.sma, "atr": b.atr,
        "sma_slope": slope / b.atr if slope is not None and b.atr else None,
        "sma_distance": (b.close - b.sma) / b.atr if b.sma is not None and b.atr else None,
        "rsi": b.rsi, "rsi_slope": change(frame, "rsi", p.momentum.slope_lookback),
        "adx": b.adx, "adx_slope": change(frame, "adx", p.market_regime.adx_slope_lookback),
        "pdi": b.pdi, "mdi": b.mdi, "di_separation": sep,
        "di_crossovers": di_crossovers(frame, p.market_regime.di_crossover_lookback),
        "ready": frame.ready}


def regime(f: dict, p: TrendPullbackParams) -> str:
    r = p.market_regime
    if not f or not f["ready"] or None in (f["adx"], f["adx_slope"], f["di_separation"], f["di_crossovers"]):
        return NO_DATA
    separated, calm = f["di_separation"] >= r.min_di_separation, f["di_crossovers"] <= r.max_di_crossovers
    strong = f["adx"] > r.min_adx
    if strong and f["adx_slope"] > 0 and separated and calm:
        return BULLISH if f["pdi"] > f["mdi"] else BEARISH
    if not strong and not (separated and calm):
        return RANGE
    return TRANSITION


def regime_fits(state: str, sign: int) -> bool:
    return state == (BULLISH if sign > 0 else BEARISH)


def trend(f: dict, p: TrendPullbackParams) -> tuple[int, str]:
    """1, -1 or 0, and why there is none."""
    if not f or not f["ready"] or f["sma_slope"] is None:
        return 0, "INSUFFICIENT_DATA"
    sign = 1 if f["close"] > f["sma"] else -1 if f["close"] < f["sma"] else 0
    slope = f["sma_slope"] * sign
    if sign == 0 or slope <= 0:
        return 0, "PRICE_AND_SMA_DISAGREE"
    if p.trend.slope_filter and slope < p.trend.min_normalized_slope:
        return 0, "SMA_FLAT"
    if p.trend.dmi_direction_filter and (f["pdi"] is None or (f["pdi"] - f["mdi"]) * sign <= 0):
        return 0, "DMI_AGAINST_TREND"
    return sign, ""


def momentum(fs: dict[str, dict], sign: int, p: TrendPullbackParams) -> dict[str, bool]:
    mid = p.momentum.rsi_midpoint

    def side(role: str) -> bool:
        x = fs[role].get("rsi")
        return x is not None and (x - mid) * sign > 0

    def moving(role: str) -> bool:
        x = fs[role].get("rsi_slope")
        return x is not None and x * sign > 0

    return {"trend_side": side("TREND"), "pullback_moving": moving("PULLBACK"), "execution_side": side("EXECUTION"),
            "execution_moving": moving("EXECUTION")}


def adx_modes(fs: dict[str, dict], sign: int) -> dict[str, bool]:
    """Which confirmation modes are satisfied."""
    rising = {r: fs[r].get("adx_slope") is not None and fs[r]["adx_slope"] > 0 for r in ROLES}
    aligned = all(fs[r].get("pdi") is not None and (fs[r]["pdi"] - fs[r]["mdi"]) * sign > 0 for r in ROLES)
    every = all(rising.values())
    return {"NONE": True, "HIGHER_ONLY": rising["TREND"], "TWO_OF_THREE": sum(rising.values()) >= 2,
            "ALL_THREE": every, "ALL_THREE_ALIGNED": every and aligned}
