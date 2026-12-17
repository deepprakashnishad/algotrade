"""Logical trading timeframes and role-based trading profiles.

This module intentionally keeps timeframe handling small:
- minute/hour/day/week/calendar-month strings
- exact ordering for TREND/PULLBACK/EXECUTION validation
- intraday minute representation for existing replay/live infrastructure

Strategies name the roles they need (see ``strategy.base.Strategy.roles``); the
profile chosen in the config decides which candles those roles are.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta


ROLE_NAMES = ("TREND", "PULLBACK", "EXECUTION")
DAY_MIN, WEEK_MIN, MONTH_MIN = 1440, 10080, 43200  # candle keys, in minutes
SAME_DAY_PROFILES = ("scalping", "intraday")  # never hold overnight, whatever the config says


@dataclass(frozen=True)
class Timeframe:
    value: str

    def __post_init__(self):
        object.__setattr__(self, "value", str(self.value).strip())
        if not self.is_valid:
            raise ValueError(f"invalid timeframe {self.value!r}")

    @property
    def is_valid(self) -> bool:
        v = self.value
        lv = v.lower()
        if v == "1M" or lv == "1mo":
            return True
        if lv.endswith("m") and lv[:-1].isdigit():
            return int(lv[:-1]) > 0
        if lv.endswith("h") and lv[:-1].isdigit():
            return int(lv[:-1]) > 0
        if lv in ("1d", "1w"):
            return True
        return False

    @property
    def canonical(self) -> str:
        v = self.value
        lv = v.lower()
        if v == "1M" or lv == "1mo":
            return "1M"
        if lv.endswith("m") and lv[:-1].isdigit():
            return f"{int(lv[:-1])}m"
        if lv.endswith("h") and lv[:-1].isdigit():
            return f"{int(lv[:-1])}h"
        if lv == "1d":
            return "1d"
        if lv == "1w":
            return "1w"
        return lv

    @property
    def duration_seconds(self) -> int:
        v = self.canonical
        if v.endswith("m") and v[:-1].isdigit():
            return int(v[:-1]) * 60
        if v.endswith("h"):
            return int(v[:-1]) * 3600
        if v == "1d":
            return 86400
        if v == "1w":
            return 604800
        if v == "1M":
            return 2678400
        raise ValueError(f"unsupported timeframe {v}")

    @property
    def minutes(self) -> int:
        """Approximate minutes used only for ordering and intraday aggregation."""
        v = self.canonical
        if v.endswith("m") and v[:-1].isdigit():
            return int(v[:-1])
        if v.endswith("h"):
            return int(v[:-1]) * 60
        if v == "1d":
            return 1440
        if v == "1w":
            return 10080
        if v == "1M":
            return 43200
        raise ValueError(f"unsupported timeframe {v}")

    @property
    def intraday(self) -> bool:
        return self.minutes < DAY_MIN

    @property
    def timedelta(self) -> timedelta:
        return timedelta(seconds=self.duration_seconds)

    @property
    def legacy_minutes(self) -> int:
        """Minute-compatible key used by the existing candle store and journal."""
        return self.minutes

    def __str__(self) -> str:
        return self.canonical


@dataclass(frozen=True)
class TradingProfile:
    name: str
    trend: Timeframe
    pullback: Timeframe
    execution: Timeframe
    overnight: bool = False
    mandatory_square_off: bool = True
    first_entry: str = "09:30"
    last_entry: str = "14:45"
    max_holding_seconds: int | None = None
    product: str = "MIS"
    live_enabled: bool = False

    def validate(self) -> "TradingProfile":
        if not (self.trend.minutes > self.pullback.minutes > self.execution.minutes):
            raise ValueError(
                f"profile {self.name}: TREND/PULLBACK/EXECUTION must decrease in duration")
        if self.live_enabled and self.name.lower() not in SAME_DAY_PROFILES:
            raise ValueError(f"profile {self.name}: live execution is not enabled")
        if self.name.lower() in SAME_DAY_PROFILES and (self.overnight or not self.mandatory_square_off):
            raise ValueError(f"profile {self.name}: positions must be squared off the same day")
        if self.overnight == self.mandatory_square_off:
            raise ValueError(f"profile {self.name}: set either overnight or mandatory_square_off, not both or neither")
        if self.product != ("CNC" if self.overnight else "MIS"):
            raise ValueError(f"profile {self.name}: product must be CNC when holding overnight and MIS otherwise")
        self._check_same_day(self.execution)
        return self

    def _check_same_day(self, tf: Timeframe) -> None:
        if not self.overnight and not tf.intraday:
            raise ValueError(f"profile {self.name} is squared off every day, so it can't trade on {tf} candles")

    def timeframes_for(self, roles: tuple[str, ...], timeframe: str | None = None) -> dict[str, Timeframe]:
        """The candle for each role a strategy uses. ``timeframe`` replaces the
        profile's candle, only for a strategy with a single role."""
        unknown = [r for r in roles if r not in ROLE_NAMES]
        if unknown:
            raise ValueError(f"unknown timeframe roles {unknown}; use {ROLE_NAMES}")
        if timeframe is None:
            return {r: self.roles[r] for r in roles}
        if len(roles) != 1:
            raise ValueError(f"timeframe = {str(timeframe)!r} only works for a strategy that uses one timeframe; "
                             "for this one change the profile's trend, pullback and execution")
        tf = Timeframe(timeframe)
        self._check_same_day(tf)
        return {roles[0]: tf}

    @property
    def roles(self) -> dict[str, Timeframe]:
        return {"TREND": self.trend, "PULLBACK": self.pullback, "EXECUTION": self.execution}


DEFAULT_PROFILES: dict[str, TradingProfile] = {
    "scalping": TradingProfile("scalping", Timeframe("15m"), Timeframe("5m"), Timeframe("2m"),
                               overnight=False, mandatory_square_off=True, first_entry="09:30",
                               last_entry="14:45", max_holding_seconds=21600, product="MIS", live_enabled=True),
    "intraday": TradingProfile("intraday", Timeframe("60m"), Timeframe("15m"), Timeframe("5m"),
                               overnight=False, mandatory_square_off=True, first_entry="09:30",
                               last_entry="14:45", max_holding_seconds=21600, product="MIS", live_enabled=True),
    "swing": TradingProfile("swing", Timeframe("1d"), Timeframe("1h"), Timeframe("15m"),
                            overnight=True, mandatory_square_off=False, first_entry="09:30",
                            last_entry="14:45", product="CNC", live_enabled=False),
    "long-term": TradingProfile("long-term", Timeframe("1M"), Timeframe("1w"), Timeframe("1d"),
                                overnight=True, mandatory_square_off=False, first_entry="09:30",
                                last_entry="14:45", product="CNC", live_enabled=False),
}


def parse_profile(profile: str | dict) -> TradingProfile:
    if isinstance(profile, str):
        if profile not in DEFAULT_PROFILES:
            raise ValueError(f"unknown trading profile {profile!r}")
        return DEFAULT_PROFILES[profile].validate()
    name = str(profile["name"])
    if name in DEFAULT_PROFILES:
        base = DEFAULT_PROFILES[name]
        base_data = {
            "name": name,
            "trend": str(base.trend),
            "pullback": str(base.pullback),
            "execution": str(base.execution),
            "overnight": base.overnight,
            "mandatory_square_off": base.mandatory_square_off,
            "first_entry": base.first_entry,
            "last_entry": base.last_entry,
            "max_holding_seconds": base.max_holding_seconds,
            "product": base.product,
            "live_enabled": base.live_enabled,
        }
    else:
        base_data = {"name": name, **profile}
    base_data.update(profile)
    base_data["trend"] = Timeframe(base_data["trend"])
    base_data["pullback"] = Timeframe(base_data["pullback"])
    base_data["execution"] = Timeframe(base_data["execution"])
    return TradingProfile(**{k: v for k, v in base_data.items() if k in TradingProfile.__dataclass_fields__}).validate()
