"""Every business parameter of the strategy, with defaults from the spec.

Loaded from the ``params`` table of the strategy entry in config.toml; unknown
keys are rejected so a typo can't silently fall back to a default.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import time

ENTRY_MODES = ("LIVE_BREAK", "CLOSE_CONFIRMATION", "CONFIRM_AND_RETEST")
EXIT_MODES = ("EXTEND_3R_5R", "FIXED_3R", "FIXED_4R", "FIXED_5R", "PROGRESSIVE", "EXTEND_PROTECT_1R")
FILTER_CODES = tuple("ABCDEFGHIJ")


@dataclass
class IndicatorParams:
    sma_fast: int = 20
    sma_slow: int = 200
    dmi_period: int = 14
    volume_period: int = 20
    # Completed candles required per timeframe before any signal (warm-up).
    min_candles_2m: int = 250
    min_candles_5m: int = 100
    min_candles_15m: int = 60


@dataclass
class FilterParams:
    # C: ATR-based candle size and stop distance
    c_min_range_atr: float = 0.5
    c_max_range_atr: float = 1.5
    c_min_stop_atr: float = 0.0
    c_max_stop_atr: float = 3.0
    c_min_stop_ticks: int = 2
    c_max_stop_ticks: int = 100000
    # D: controlled SMA extension
    d_base_max_distance_atr: float = 0.5
    d_strong_rising_max_distance_atr: float = 1.0
    d_strong_adx: float = 30.0
    d_max_entry_sma_distance_atr: float = 1.5
    # F: moving average separation
    f_min_separation_atr: float = 0.5
    # G: resistance / reward space
    g_min_reward_r: float = 3.0
    g_pivot_strength: int = 2  # bars on each side for a confirmed swing high
    g_pivot_lookback: int = 150  # 2-minute candles
    g_opening_range_minutes: int = 15
    # H: volume
    h_setup_max_ratio: float = 1.5  # setup volume <= x * average (no climactic selling)
    h_trigger_min_ratio: float = 1.0  # projected trigger-candle volume >= x * average
    h_min_elapsed_s: float = 20.0  # don't project volume from the first seconds of a candle
    # I: market structure
    i_pivot_strength: int = 2
    i_lookback: int = 150
    # J: liquidity and execution quality
    j_max_spread_pct: float = 0.05
    j_max_spread_ticks: int = 3
    j_min_depth_multiple: float = 10.0  # best ask qty >= x * order qty
    j_min_avg_volume: float = 5000.0  # 20-candle average 2-minute volume
    j_max_slippage_r: float = 0.1  # half-spread as a fraction of initial risk
    j_max_charges_r: float = 0.5  # round-trip charges / initial risk (money)


@dataclass
class StrategyParams:
    adx_min_2m: float = 20.0
    proximity_max_atr: float = 0.5
    strong_trend_adx_15m: float = 30.0
    stop_buffer_ticks: int = 1
    max_entry_slippage_ticks: int = 10
    max_entry_slippage_r: float = 0.3
    # How long a setup can trigger an entry, in execution candles after the setup candle.
    # With intraday candles it also ends with the day; daily candles count trading days.
    setup_valid_candles: int = 1
    setup_low_invalidates: bool = True  # drop the setup when the price reaches its low before the entry
    retest_expiry_s: float = 240.0
    first_entry: time = time(9, 30)
    last_entry: time = time(14, 45)
    virtual_slippage_ticks: int = 1  # shadow fills: added on top of bid/ask
    default_quantity: int = 1
    max_test_quantity: int = 1  # hard cap during initial testing; quantities are never raised automatically
    trade_limit: int = 10  # completed real trades per stock before REVIEW_PENDING
    approve_increment: int = 10  # extra trades granted by one approval
    max_rejection_log_per_day: int = 2000  # cap on persisted rejected-setup rows per day
    shadow_enabled: bool = True
    indicators: IndicatorParams = field(default_factory=IndicatorParams)
    filters: FilterParams = field(default_factory=FilterParams)


@dataclass
class VariantConfig:
    id: str
    description: str = ""
    entry_mode: str = "LIVE_BREAK"
    exit_mode: str = "EXTEND_3R_5R"
    filters: tuple[str, ...] = ()

    def __post_init__(self):
        if self.entry_mode not in ENTRY_MODES:
            raise ValueError(f"{self.id}: entry_mode must be one of {ENTRY_MODES}")
        if self.exit_mode not in EXIT_MODES:
            raise ValueError(f"{self.id}: exit_mode must be one of {EXIT_MODES}")
        bad = [f for f in self.filters if f not in FILTER_CODES]
        if bad:
            raise ValueError(f"{self.id}: unknown filters {bad}")
        self.filters = tuple(self.filters)


HIGH_PRIORITY_FILTERS = ("A", "C", "D", "E", "G")

DEFAULT_SHADOW_VARIANTS = [
    VariantConfig("V0", "Original baseline"),
    VariantConfig("V1", "Baseline + multi-timeframe DI alignment", filters=("A",)),
    VariantConfig("V2", "Baseline + ATR candle size", filters=("C",)),
    VariantConfig("V3", "Baseline + controlled SMA extension", filters=("D",)),
    VariantConfig("V4", "Baseline + VWAP", filters=("E",)),
    VariantConfig("V5", "Baseline + resistance / reward space", filters=("G",)),
    VariantConfig("V6", "Baseline + sustained SMA slope", filters=("B",)),
    VariantConfig("V7", "Baseline + volume confirmation", filters=("H",)),
    VariantConfig("V8", "Baseline + market structure", filters=("I",)),
    VariantConfig("V9", "Baseline + liquidity", filters=("J",)),
    VariantConfig("V10", "Combined high-priority filters (A, C, D, E, G)", filters=HIGH_PRIORITY_FILTERS),
    # Entry modes, each with baseline filters and baseline exit (no Cartesian product)
    VariantConfig("E1", "Entry: close confirmation", entry_mode="CLOSE_CONFIRMATION"),
    VariantConfig("E2", "Entry: confirm and retest", entry_mode="CONFIRM_AND_RETEST"),
    # Exit modes, each with baseline entry and filters
    VariantConfig("X1", "Exit: fixed 3R", exit_mode="FIXED_3R"),
    VariantConfig("X2", "Exit: fixed 4R", exit_mode="FIXED_4R"),
    VariantConfig("X3", "Exit: fixed 5R", exit_mode="FIXED_5R"),
    VariantConfig("X4", "Exit: progressive profit protection", exit_mode="PROGRESSIVE"),
    VariantConfig("X5", "Exit: conditional extension + 1R lock at 3R", exit_mode="EXTEND_PROTECT_1R"),
]

REAL_VARIANT = VariantConfig("V0", "Original baseline")


def _coerce(cls, data: dict):
    known = {f.name: f for f in fields(cls)}
    kwargs = {}
    for k, v in (data or {}).items():
        if k not in known:
            raise ValueError(f"unknown parameter {cls.__name__}.{k}")
        default = getattr(cls(), k) if not is_dataclass(known[k].type) else None
        if isinstance(default, time) and isinstance(v, str):
            v = time.fromisoformat(v)
        kwargs[k] = v
    return cls(**kwargs)


def parse_params(raw: dict | None) -> StrategyParams:
    raw = dict(raw or {})
    ind = _coerce(IndicatorParams, raw.pop("indicators", {}))
    flt = _coerce(FilterParams, raw.pop("filters", {}))
    p = _coerce(StrategyParams, raw)
    p.indicators, p.filters = ind, flt
    if p.default_quantity > p.max_test_quantity:
        raise ValueError("default_quantity cannot exceed max_test_quantity")
    if not p.first_entry < p.last_entry:
        raise ValueError("first_entry must be before last_entry")
    if type(p.setup_valid_candles) is not int or p.setup_valid_candles < 1:
        raise ValueError("setup_valid_candles must be a whole number, 1 or more")
    if type(p.setup_low_invalidates) is not bool:
        raise ValueError("setup_low_invalidates must be true or false")
    return p


def with_profile_window(raw: dict, profile) -> dict:
    """Entry window: the strategy's own ``first_entry``/``last_entry``, else the profile's."""
    return {"first_entry": profile.first_entry, "last_entry": profile.last_entry, **raw}


def parse_variants(raw: list[dict] | None) -> list[VariantConfig]:
    if not raw:
        return list(DEFAULT_SHADOW_VARIANTS)
    out = [VariantConfig(**{**r, "filters": tuple(r.get("filters", ()))}) for r in raw]
    ids = [v.id for v in out]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate shadow variant ids")
    return out
