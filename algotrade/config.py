"""Configuration, loaded from TOML and validated up front.

Anything that is unsafe (square-off after the broker cutoff, live mode without
explicit consent, missing loss limit) fails at load time rather than at 3:20 PM.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from datetime import datetime, time
from pathlib import Path

from .market_sessions import MarketSessions, MarketSessionsConfig
from .timeframes import DEFAULT_PROFILES, parse_profile

SUPPORTED_TIMEFRAMES = (1, 2, 3, 5, 15, 30, 60)

# Zerodha's own MIS auto square-off (support.zerodha.com, checked Dec 2026):
# equity 15:25, F&O 15:26. We must be flat well before these.
BROKER_CUTOFF = {"EQ": time(15, 25), "FO": time(15, 26)}
MIN_CUTOFF_MARGIN_MIN = 5

LIVE_CONSENT_ENV = "ALGOTRADE_ALLOW_LIVE"
LIVE_CONSENT_VALUE = "I_ACCEPT_REAL_MONEY_RISK"


class ConfigError(ValueError):
    pass


def _t(s: str | time) -> time:
    if isinstance(s, time):
        return s
    parts = [int(p) for p in s.split(":")]
    return time(*parts)


@dataclass
class SessionConfig:
    market_open: time = time(9, 15)
    market_close: time = time(15, 30)
    # Default entry window: avoid the opening auction noise, stop entries mid-afternoon.
    first_entry: time = time(9, 20)
    last_entry: time = time(14, 45)
    square_off: time = time(15, 10)
    # Seconds allowed to confirm flat positions before escalating to CRITICAL alerts.
    square_off_confirm_timeout_s: int = 120
    # Exchange holidays (YYYY-MM-DD). Fill from NSE's official circular each year;
    # the app refuses to start a trading session on these dates.
    holidays: list = field(default_factory=list)

    def is_open(self, now: datetime) -> bool:
        """Is the exchange open for normal trading at ``now``?"""
        return (now.weekday() < 5 and now.date().isoformat() not in self.holidays
                and self.market_open <= now.time() < self.market_close)


@dataclass
class RiskConfig:
    max_trades_per_day: int = 5
    max_daily_loss: float = 2000.0  # rupees, positive number, includes estimated charges
    max_open_positions: int = 1
    cooldown_seconds: int = 300
    square_off_on_daily_loss: bool = True
    max_order_value: float = 200000.0  # rupees per order, guards against fat-finger sizing
    # Max seconds since last tick on a subscribed instrument before entries are blocked.
    stale_tick_seconds: float = 10.0
    max_total_exposure: float = 500000.0  # rupees: sum of open position values incl. the new one
    max_aggregate_risk: float = 5000.0  # rupees: sum of (entry - stop) x qty over open positions


@dataclass
class ExecutionConfig:
    entry_order_type: str = "LIMIT"  # LIMIT (marketable limit) or MARKET
    entry_limit_buffer_ticks: int = 2  # how far through the LTP a marketable limit goes
    entry_timeout_s: float = 10.0  # cancel unfilled remainder after this
    exit_limit_buffer_ticks: int = 5
    exit_retry_s: float = 5.0  # re-price an unfilled exit after this
    exit_max_attempts: int = 5
    market_protection_pct: float = 2.0  # sent with MARKET orders (Kite requires non-zero)
    # Kite's documented limit is 10 orders/sec, 400/min, 5000/day; stay under it.
    max_orders_per_second: int = 8
    max_orders_per_minute: int = 300
    max_orders_per_day: int = 3000
    reconcile_interval_s: float = 15.0
    order_poll_interval_s: float = 2.0
    # Broker-side protective stop: an SL (stop-limit) order rests at the broker for every
    # open position, so the stop survives an app crash or disconnect.
    protective_stop: bool = True
    protective_sl_limit_ticks: int = 20  # SL limit price this many ticks beyond the trigger
    protective_verify_s: float = 5.0  # broker must acknowledge the SL within this time
    stop_trigger_grace_s: float = 3.0  # let a triggered SL fill before converting it to a limit exit
    ack_timeout_s: float = 5.0  # unacknowledged orders older than this block new entries


@dataclass
class PaperConfig:
    slippage_ticks: int = 1
    partial_fill_ratio: float = 1.0  # <1.0 fills orders in chunks, for testing


@dataclass
class ChargesConfig:
    """Zerodha charges (zerodha.com/charges, checked Dec 2026). Verify periodically."""

    eq_brokerage_pct: float = 0.03
    eq_brokerage_cap: float = 20.0
    eq_stt_sell_pct: float = 0.025
    eq_txn_pct_nse: float = 0.00307
    eq_txn_pct_bse: float = 0.00375
    opt_brokerage_flat: float = 20.0
    opt_stt_sell_pct: float = 0.15
    opt_txn_pct_nse: float = 0.03553
    opt_txn_pct_bse: float = 0.0325
    sebi_per_crore: float = 10.0
    stamp_buy_pct: float = 0.003
    # Equity held overnight (delivery): no brokerage, but higher taxes and a DP fee per sale.
    delivery_stt_pct: float = 0.1  # on both sides
    delivery_stamp_buy_pct: float = 0.015
    delivery_dp_sell_flat: float = 15.34  # including GST
    gst_pct: float = 18.0


@dataclass
class InstrumentConfig:
    symbol: str  # "NSE:RELIANCE" or "NSE:NIFTY 50"
    timeframes: list[int] = field(default_factory=lambda: [1, 5])
    quantity: int = 1  # shares for equity; lots for options
    options_name: str | None = None  # e.g. "NIFTY"; enables option execution
    options_exchange: str = "NFO"
    strike_step: float | None = None  # strike interval; inferred from chain if None


@dataclass
class AlertConfig:
    telegram_bot_token_env: str = "ALGOTRADE_TELEGRAM_TOKEN"
    telegram_chat_id_env: str = "ALGOTRADE_TELEGRAM_CHAT_ID"


@dataclass
class AppConfig:
    mode: str = "paper"  # paper | live
    data_dir: str = "./data"
    kite_api_key_env: str = "KITE_API_KEY"
    kite_access_token_file: str = "./data/access_token.txt"
    warmup_days: int = 5
    candle_history: int = 500
    session: SessionConfig = field(default_factory=SessionConfig)
    market_sessions: MarketSessionsConfig = field(default_factory=MarketSessionsConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    paper: PaperConfig = field(default_factory=PaperConfig)
    charges: ChargesConfig = field(default_factory=ChargesConfig)
    alerts: AlertConfig = field(default_factory=AlertConfig)
    dashboard_port: int = 8765  # 0 disables the dashboard; always bound to 127.0.0.1
    instruments: list[InstrumentConfig] = field(default_factory=list)
    strategies: list[dict] = field(default_factory=list)
    trading_profiles: dict = field(default_factory=dict)

    @property
    def is_live(self) -> bool:
        return self.mode == "live"

    def sessions(self) -> MarketSessions:
        return MarketSessions(self.market_sessions, self.session.market_open, self.session.market_close)

    def validate(self) -> "AppConfig":
        s, r, e = self.session, self.risk, self.execution
        if self.mode not in ("paper", "live"):
            raise ConfigError(f"mode must be 'paper' or 'live', got {self.mode!r}")
        if self.is_live and os.environ.get(LIVE_CONSENT_ENV) != LIVE_CONSENT_VALUE:
            raise ConfigError(
                f"Live mode needs the environment variable {LIVE_CONSENT_ENV}={LIVE_CONSENT_VALUE}. "
                "Run in paper mode until the strategy is proven."
            )
        if not (s.market_open <= s.first_entry < s.last_entry < s.square_off < s.market_close):
            raise ConfigError(
                "Session times must satisfy market_open <= first_entry < last_entry < square_off < market_close"
            )
        cutoff = min(BROKER_CUTOFF.values())
        latest = _minus_minutes(cutoff, MIN_CUTOFF_MARGIN_MIN)
        if s.square_off > latest:
            raise ConfigError(
                f"square_off {s.square_off} must be at or before {latest} "
                f"({MIN_CUTOFF_MARGIN_MIN} min before Zerodha's {cutoff} auto square-off)"
            )
        if r.max_daily_loss <= 0:
            raise ConfigError("risk.max_daily_loss must be a positive rupee amount")
        if r.max_trades_per_day < 1 or r.max_open_positions < 1:
            raise ConfigError("risk.max_trades_per_day and risk.max_open_positions must be >= 1")
        if r.cooldown_seconds < 0:
            raise ConfigError("risk.cooldown_seconds cannot be negative")
        if e.entry_order_type not in ("LIMIT", "MARKET"):
            raise ConfigError("execution.entry_order_type must be LIMIT or MARKET")
        if e.max_orders_per_second > 10:
            raise ConfigError("execution.max_orders_per_second cannot exceed Kite's limit of 10")
        if e.market_protection_pct <= 0:
            raise ConfigError("execution.market_protection_pct must be > 0 (Kite rejects 0)")
        for inst in self.instruments:
            bad = [tf for tf in inst.timeframes if tf not in SUPPORTED_TIMEFRAMES]
            if bad:
                raise ConfigError(f"{inst.symbol}: unsupported timeframes {bad}; use {SUPPORTED_TIMEFRAMES}")
            if inst.quantity < 1:
                raise ConfigError(f"{inst.symbol}: quantity must be >= 1")
        for sc in self.strategies:
            if not isinstance(sc.get("replay_only", False), bool):
                raise ConfigError(f"{sc.get('name')}: replay_only must be true or false")
        self._check_market_sessions()
        return self

    def _check_market_sessions(self) -> None:
        from .strategy.instances import selected_profiles  # it needs this module

        try:
            sessions = self.sessions()
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        for sc in self.strategies:
            if "allowed_sessions" in sc:
                try:
                    sessions.check_entry(sc, {**DEFAULT_PROFILES, **self.trading_profiles},
                                         selected_profiles(sc.get("params", {})))
                except ValueError as exc:
                    raise ConfigError(f"{sc.get('name')}: {exc}") from None


def _minus_minutes(t: time, minutes: int) -> time:
    total = t.hour * 60 + t.minute - minutes
    return time(total // 60, total % 60)


def _build(cls, data: dict):
    kwargs = {}
    known = {f.name: f for f in fields(cls)}
    for k, v in data.items():
        if k not in known:
            raise ConfigError(f"Unknown config key {cls.__name__}.{k}")
        kwargs[k] = v
    obj = cls(**kwargs)
    for f in fields(obj):
        val = getattr(obj, f.name)
        if isinstance(val, str) and f.type in ("time", time):
            setattr(obj, f.name, _t(val))
    return obj


def load_config(path: str | Path) -> AppConfig:
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    return config_from_dict(raw)


def config_from_dict(raw: dict) -> AppConfig:
    raw = dict(raw)
    sections = {
        "session": SessionConfig,
        "market_sessions": MarketSessionsConfig,
        "risk": RiskConfig,
        "execution": ExecutionConfig,
        "paper": PaperConfig,
        "charges": ChargesConfig,
        "alerts": AlertConfig,
    }
    built = {name: _build(cls, raw.pop(name, {})) for name, cls in sections.items()}
    instruments = [_build(InstrumentConfig, d) for d in raw.pop("instruments", [])]
    strategies = raw.pop("strategies", [])
    trading_profiles_raw = raw.pop("trading_profiles", [])
    trading_profiles = dict(DEFAULT_PROFILES)  # the built-in ones always exist; the config can change them
    if isinstance(trading_profiles_raw, dict):
        trading_profiles_raw = [{"name": name, **profile} for name, profile in trading_profiles_raw.items()]
    for item in trading_profiles_raw:
        profile = parse_profile(item)
        trading_profiles[profile.name] = profile
    cfg = _build(AppConfig, raw)
    for name, obj in built.items():
        setattr(cfg, name, obj)
    cfg.instruments = instruments
    cfg.strategies = strategies
    cfg.trading_profiles = trading_profiles
    return cfg.validate()
