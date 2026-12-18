"""Which strategy instances a ``[[strategies]]`` config entry asks for.

One entry can run the same strategy on several profiles, and a strategy that
uses a single timeframe on several timeframes. Every combination is its own
instance with its own candles, setups and positions:

    [strategies.params]
    profiles = ["intraday", "swing"]      # or profile = "swing"; default scalping

    # only for a strategy with one role (optional; default: the profile's candle)
    timeframe = "10m"
    timeframes = ["5m", "15m"]            # one instance each, on every profile
    timeframes = { intraday = ["5m", "15m"], swing = "1h" }   # chosen per profile

    # any other parameter can differ per profile; the rest is shared
    [strategies.params.per_profile.swing]
    some_parameter = 3
"""

from __future__ import annotations

from dataclasses import dataclass

from ..timeframes import Timeframe, TradingProfile
from .base import Strategy

SELECTORS = ("profile", "profiles", "timeframe", "timeframes")


@dataclass
class Instance:
    name: str
    profile: TradingProfile
    timeframes: dict[str, Timeframe]  # role -> candle
    params: dict  # constructor params, including profile and timeframe


def _as_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else [value]


def selected_profiles(params: dict) -> list[str]:
    if "profile" in params and "profiles" in params:
        raise ValueError("set either profile or profiles, not both")
    names = _as_list(params.get("profiles", params.get("profile", "scalping")))
    if not names or len(set(names)) != len(names):
        raise ValueError(f"profiles must list each profile once, got {names}")
    return names


def profile_params(params: dict, profile: str, shared: tuple[str, ...] = ()) -> dict:
    """``params`` as ``profile`` sees them: its ``per_profile`` table on top. Nested
    tables are merged key by key. ``shared`` parameters can't differ per profile."""
    out = {k: v for k, v in params.items() if k != "per_profile"}
    for name, table in params.get("per_profile", {}).items():
        if not isinstance(table, dict):
            raise ValueError(f"per_profile.{name} must be a table")
        fixed = sorted(set(table) & {*SELECTORS, "per_profile", *shared})
        if fixed:
            raise ValueError(f"per_profile.{name}: {', '.join(fixed)} can't differ per profile")
    for k, v in params.get("per_profile", {}).get(profile, {}).items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _selected_timeframes(params: dict, profiles: list[str]) -> dict[str, list]:
    if "timeframe" in params and "timeframes" in params:
        raise ValueError("set either timeframe or timeframes, not both")
    raw = params.get("timeframes", params.get("timeframe"))
    if isinstance(raw, dict):
        unknown = sorted(set(raw) - set(profiles))
        if unknown:
            raise ValueError(f"timeframes given for profiles that are not selected: {unknown}")
        chosen = {p: _as_list(raw.get(p)) for p in profiles}
    else:
        chosen = {p: _as_list(raw) for p in profiles}
    for p, tfs in chosen.items():
        canonical = [t if t is None else str(Timeframe(t)) for t in tfs]
        lengths = [t if t is None else Timeframe(t).duration_seconds for t in canonical]  # 60m and 1h are one candle
        if not canonical or len(set(lengths)) != len(lengths):
            raise ValueError(f"timeframes must list each timeframe once, got {tfs}")
        chosen[p] = canonical
    return chosen


def strategy_id(entry: dict, klass: type[Strategy]) -> str:
    """What the journal calls a strategy: its name in the config, or a fixed id."""
    return klass.journal_id or entry["name"]


def replay_instance(entry: dict, klass: type[Strategy], profiles: dict[str, TradingProfile], profile: str,
                    timeframe: str | None = None) -> Instance:
    """The one instance a replay runs. ``profile`` need not be selected in the config.
    A strategy that runs on several timeframes there needs ``timeframe``."""
    params = entry.get("params", {})
    chosen = params.get("timeframes", params.get("timeframe"))
    chosen = chosen.get(profile) if isinstance(chosen, dict) else chosen
    if timeframe:
        chosen = timeframe
    selected = {k: v for k, v in params.items() if k not in SELECTORS}
    selected |= {"profile": profile, **({"timeframes": chosen} if chosen else {})}
    found = instances({**entry, "params": selected}, klass, profiles)
    if len(found) > 1:
        raise ValueError(f"{entry['name']} runs on several timeframes; choose one of "
                         + ", ".join(str(next(iter(i.timeframes.values()))) for i in found))
    return found[0]


def instances(entry: dict, klass: type[Strategy], profiles: dict[str, TradingProfile]) -> list[Instance]:
    name = entry["name"]
    if not klass.roles:
        raise ValueError(f"{name}: {klass.__name__} must name the timeframe roles it uses (roles = ...) "
                         "instead of fixed candles")
    params = dict(entry.get("params", {}))
    try:
        names = selected_profiles(params)
        chosen = _selected_timeframes(params, names)
        unknown = sorted(set(params.get("per_profile", {})) - set(profiles))
        if unknown:
            raise ValueError(f"per_profile has unknown trading profiles: {unknown}")
        out = []
        for p in names:
            if p not in profiles:
                raise ValueError(f"unknown trading profile {p!r}; use one of {sorted(profiles)}")
            rest = {k: v for k, v in profile_params(params, p, klass.shared_params).items() if k not in SELECTORS}
            for tf in chosen[p]:
                out.append(Instance(f"{name}:{p}" + (f":{tf}" if tf else ""), profiles[p],
                                    klass.choose_timeframes(profiles[p], rest, tf),
                                    {**rest, "profile": profiles[p], "timeframe": tf}))
        return out
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from None
