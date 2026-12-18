"""Settings of trend-pullback-v1 and the research variants, which are nothing but settings."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields

ADX_MODES = ("NONE", "HIGHER_ONLY", "TWO_OF_THREE", "ALL_THREE", "ALL_THREE_ALIGNED")
ENTRIES = ("BREAKOUT", "STRUCTURAL_RETEST")
EXITS = ("FIXED_RR", "STRUCTURAL_TRAIL", "OPPOSITE_STRUCTURE")


@dataclass(frozen=True)
class Indicators:
    sma: int = 20
    rsi: int = 14
    adx: int = 14  # ADX, DI+ and DI- come from one calculation
    atr: int = 14  # same calculation, so the same period


@dataclass(frozen=True)
class MarketRegime:
    enabled: bool = True
    min_adx: float = 20.0
    adx_slope_lookback: int = 3
    min_di_separation: float = 5.0
    max_di_crossovers: int = 2
    di_crossover_lookback: int = 10


@dataclass(frozen=True)
class Trend:
    sma_slope_lookback: int = 3
    slope_filter: bool = True
    min_normalized_slope: float = 0.10
    dmi_direction_filter: bool = False  # the regime filter already demands it when it is on


@dataclass(frozen=True)
class Momentum:
    enabled: bool = True
    rsi_midpoint: float = 50.0
    slope_lookback: int = 3


@dataclass(frozen=True)
class Structure:
    pivot_left_bars: int = 2
    pivot_right_bars: int = 2


@dataclass(frozen=True)
class Pullback:
    min_retracement: float = 0.20
    max_retracement: float = 0.50


@dataclass(frozen=True)
class Confirmation:
    adx_mode: str = "ALL_THREE_ALIGNED"


@dataclass(frozen=True)
class Entry:
    type: str = "STRUCTURAL_RETEST"
    expiry_candles: int = 5
    fill_through_ticks: int = 1  # replay: how far beyond the limit a bar must trade to count as a fill


@dataclass(frozen=True)
class Risk:
    stop_buffer_atr: float = 0.1
    stop_distance_filter: bool = True
    max_stop_atr: float = 2.0


@dataclass(frozen=True)
class Exit:
    type: str = "FIXED_RR"
    target_rr: float = 3.0


@dataclass(frozen=True)
class TrendPullbackParams:
    quantity: int | None = None  # None: the instrument's quantity in the config
    indicators: Indicators = field(default_factory=Indicators)
    market_regime: MarketRegime = field(default_factory=MarketRegime)
    trend: Trend = field(default_factory=Trend)
    momentum: Momentum = field(default_factory=Momentum)
    structure: Structure = field(default_factory=Structure)
    pullback: Pullback = field(default_factory=Pullback)
    confirmation: Confirmation = field(default_factory=Confirmation)
    entry: Entry = field(default_factory=Entry)
    risk: Risk = field(default_factory=Risk)
    exit: Exit = field(default_factory=Exit)

    @classmethod
    def parse(cls, raw: dict) -> "TrendPullbackParams":
        raw = {k: v for k, v in raw.items() if k not in ("profile", "timeframe")}
        known = {f.name: f for f in fields(cls)}
        unknown = sorted(set(raw) - set(known))
        if unknown:
            raise ValueError(f"unknown settings {unknown}")
        values = {}
        for name, value in raw.items():
            if name == "quantity":
                if type(value) is not int or value < 1:
                    raise ValueError("quantity must be a whole number from 1")
                values[name] = value
            else:
                values[name] = _table(known[name].default_factory, name, value)
        p = cls(**values)
        p._check()
        return p

    def _check(self) -> None:
        for name, value, allowed in (("confirmation.adx_mode", self.confirmation.adx_mode, ADX_MODES),
                                     ("entry.type", self.entry.type, ENTRIES), ("exit.type", self.exit.type, EXITS)):
            if value not in allowed:
                raise ValueError(f"{name} must be one of {list(allowed)}, got {value!r}")
        if self.indicators.adx != self.indicators.atr:
            raise ValueError("indicators.adx and indicators.atr come from one calculation and must be equal")
        for name, value, low in (
                *((f"indicators.{k}", v, 2) for k, v in asdict(self.indicators).items()),
                ("market_regime.adx_slope_lookback", self.market_regime.adx_slope_lookback, 1),
                ("market_regime.di_crossover_lookback", self.market_regime.di_crossover_lookback, 1),
                ("trend.sma_slope_lookback", self.trend.sma_slope_lookback, 1),
                ("momentum.slope_lookback", self.momentum.slope_lookback, 1),
                ("structure.pivot_left_bars", self.structure.pivot_left_bars, 1),
                ("structure.pivot_right_bars", self.structure.pivot_right_bars, 1),
                ("entry.expiry_candles", self.entry.expiry_candles, 1)):
            if value < low:
                raise ValueError(f"{name} must be at least {low}")
        if not 0 < self.pullback.min_retracement < self.pullback.max_retracement < 1:
            raise ValueError("pullback needs 0 < min_retracement < max_retracement < 1")
        if self.exit.target_rr <= 0 or self.risk.max_stop_atr <= 0:
            raise ValueError("exit.target_rr and risk.max_stop_atr must be above 0")

    @property
    def longest_lookback(self) -> int:
        return max(self.market_regime.adx_slope_lookback, self.market_regime.di_crossover_lookback,
                   self.trend.sma_slope_lookback, self.momentum.slope_lookback)


def _table(klass, name: str, raw) -> object:
    if not isinstance(raw, dict):
        raise ValueError(f"{name} must be a table")
    types = {f.name: type(f.default) for f in fields(klass)}
    unknown = sorted(set(raw) - set(types))
    if unknown:
        raise ValueError(f"unknown settings {unknown} in {name}")
    out = {}
    for key, value in raw.items():
        want = types[key]
        if want is float and type(value) is int:
            value = float(value)
        if type(value) is not want:
            raise ValueError(f"{name}.{key} must be {want.__name__}, got {value!r}")
        if want in (int, float) and value < 0:
            raise ValueError(f"{name}.{key} must not be negative")
        out[key] = value
    return klass(**out)


# ------------------------------------------------------------------ variants
def _variant(text: str, *, regime=False, momentum=False, adx="NONE", entry="BREAKOUT", stop=False,
             exit="FIXED_RR", sessions: list[str] | None = None) -> dict:
    """Every switch is set, so a variant means the same whatever the config has switched on.
    The thresholds are the config's."""
    return {"description": text, "allowed_sessions": sessions, "params": {
        "market_regime": {"enabled": regime}, "momentum": {"enabled": momentum}, "confirmation": {"adx_mode": adx},
        "entry": {"type": entry}, "risk": {"stop_distance_filter": stop}, "exit": {"type": exit}}}


def variants(sessions: list[str]) -> dict[str, dict]:
    strict, retest = "ALL_THREE_ALIGNED", "STRUCTURAL_RETEST"
    full = dict(regime=True, momentum=True, adx=strict, entry=retest, stop=True)
    out = {
        "V1": _variant("SMA trend, pullback, entry at the structural breakout"),
        "V2": _variant("V1 + higher-timeframe regime filter", regime=True),
        "V3": _variant("V2 + RSI momentum", regime=True, momentum=True),
        "V4": _variant("V3 + ADX rising and aligned on all three timeframes", regime=True, momentum=True, adx=strict),
        "V5": _variant("V4 + limit entry at the retest", regime=True, momentum=True, adx=strict, entry=retest),
        "V6": _variant("V5 + stop distance filter (the complete strategy)", **full),
        **{f"V7-{s}": _variant(f"V6, entries in {s} only", **full, sessions=[s]) for s in sessions},
        "V8-trail": _variant("V6 with a structural trailing stop instead of the target", **full, exit="STRUCTURAL_TRAIL"),
        "V8-structure": _variant("V6 leaving on the opposite structure instead of the target", **full,
                                 exit="OPPOSITE_STRUCTURE"),
        "F-momentum": _variant("V1 + RSI momentum only", momentum=True),
        "F-stop": _variant("V1 + stop distance filter only", stop=True),
        "F-retest": _variant("V1 + limit entry at the retest only", entry=retest),
        "A-higher": _variant("V1 + ADX rising on the trend timeframe", adx="HIGHER_ONLY"),
        "A-two": _variant("V1 + ADX rising on two of three", adx="TWO_OF_THREE"),
        "A-all": _variant("V1 + ADX rising on all three", adx="ALL_THREE"),
        "A-aligned": _variant("V1 + ADX rising and aligned on all three", adx=strict),
    }
    return out
