"""Settings shared by the strategies that trade signals of the consolidation scanner, and the one
effective configuration of the scanner a deployment trades from.

Each strategy adds its own tables (entry, risk, ...) and parses them with ``parse_tables``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from pathlib import Path

from ...scanners.bars import TIMEFRAMES, analysis_timeframe, available
from ...scanners.consolidation import VOLUME
from ...timeframes import DAY_MIN

SCANNER_TIMEFRAMES = ("5m", "15m", "30m", "1h", "4h", "1d")
EXECUTION_TIMEFRAMES = ("2m", "5m", "15m", "30m", "1h")
DEFAULT_STORE = "data/scanners.json"
KIND = "consolidation"
# Settings of a [[strategies]] entry the instance machinery uses; not the strategy's own.
IGNORED = frozenset({"profile", "profiles", "timeframe", "timeframes", "per_profile", "watchlist"})


class ConfigError(ValueError):
    """A deployment that can't run, in plain words."""


@dataclass(frozen=True)
class Scanner:
    config_ref: str = ""          # a saved scanner, by id or name; or ``params`` instead
    timeframe: str | None = None  # overrides the saved scanner's timeframe for this deployment only
    overrides: dict = field(default_factory=dict)  # other settings of the saved scanner, for this deployment only
    params: dict | None = None    # a scanner configuration written out in full, instead of ``config_ref``
    store: str = DEFAULT_STORE    # where saved scanners are: <data_dir>/scanners.json


@dataclass(frozen=True)
class Execution:
    timeframe: str = "5m"
    atr_period: int = 14


@dataclass(frozen=True)
class Pullback:
    min_candles: int = 2
    max_candles: int = 6
    min_retracement: float = 0.25
    max_retracement: float = 0.70
    volume_contraction: bool = False  # off by default
    max_volume_ratio: float = 1.0     # average pullback volume / average impulse volume
    range_contraction: bool = False   # off by default
    max_range_ratio: float = 1.0      # average pullback range / average impulse range


def whole(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_tables(cls, params: dict, name: str) -> dict:
    """``[strategies.params]`` into the tables of the dataclass ``cls``, each a dataclass of its own.
    Unknown names are refused."""
    known = {f.name: f for f in fields(cls)}
    if unknown := sorted(set(params) - set(known) - IGNORED):
        raise ConfigError(f"unknown {name} settings: {', '.join(unknown)}")
    out = {}
    for key, f in known.items():
        table = params.get(key, {})
        if not isinstance(table, dict):
            raise ConfigError(f"{key} must be a table")
        kind = f.default_factory
        allowed = {x.name for x in fields(kind)}
        if unknown := sorted(set(table) - allowed):
            raise ConfigError(f"unknown settings in {key}: {', '.join(unknown)}")
        out[key] = kind(**table)
    return out


def common_checks(s: Scanner, x: Execution, pb: Pullback) -> list[tuple[bool, str]]:
    return [
        (bool(s.config_ref) != (s.params is not None),
         "scanner: set either config_ref (a saved scanner) or params, not both or neither"),
        (s.timeframe is None or s.timeframe in SCANNER_TIMEFRAMES,
         f"scanner.timeframe {s.timeframe!r} is not supported; use one of {', '.join(SCANNER_TIMEFRAMES)}"),
        (x.timeframe in EXECUTION_TIMEFRAMES,
         f"execution.timeframe {x.timeframe!r} is not supported; use one of {', '.join(EXECUTION_TIMEFRAMES)}"),
        (whole(x.atr_period) and x.atr_period >= 2, "execution.atr_period must be a whole number of at least 2"),
        (whole(pb.min_candles) and whole(pb.max_candles) and 1 <= pb.min_candles <= pb.max_candles,
         "pullback: 1 <= min_candles <= max_candles, whole numbers"),
        (number(pb.min_retracement) and number(pb.max_retracement) and 0 <= pb.min_retracement < pb.max_retracement <= 1,
         "pullback: 0 <= min_retracement < max_retracement <= 1 (fractions of the impulse)"),
        (number(pb.max_volume_ratio) and pb.max_volume_ratio > 0, "pullback.max_volume_ratio must be above 0"),
        (number(pb.max_range_ratio) and pb.max_range_ratio > 0, "pullback.max_range_ratio must be above 0"),
    ]


def raise_first(checks: list[tuple[bool, str]]) -> None:
    for ok, why in checks:
        if not ok:
            raise ConfigError(why)


# ------------------------------------------------------------------ the scanner
def effective_scanner(s: Scanner, traded: tuple[str, ...], none_traded: str) -> dict:
    """The one configuration of the scanner a deployment trades from: the saved scanner with the
    deployment's timeframe and overrides laid over it, checked by the scanner itself. The saved
    scanner is read, never changed. ``traded``: the scanner's signal types the strategy trades, at
    least one of which must be on; ``none_traded`` says so otherwise.
    Returns ``{"source", "id", "name", "saved", "overrides", "params"}``."""
    from ...scanners.kinds import KINDS
    from ...scanners.store import ScannerStore, StoreError

    kind = KINDS[KIND]
    if s.config_ref:
        try:
            saved = ScannerStore(Path(s.store)).all()["scanners"]
        except StoreError as exc:
            raise ConfigError(f"scanner.config_ref: the saved scanners can't be read ({exc})") from None
        found = [x for x in saved if x["id"] == s.config_ref] or \
                [x for x in saved if x["name"].casefold() == s.config_ref.casefold()]
        if not found:
            raise ConfigError(f"scanner.config_ref: no saved scanner {s.config_ref!r} in {s.store}")
        if len(found) > 1:
            raise ConfigError(f"scanner.config_ref: {len(found)} saved scanners are called {s.config_ref!r}; use its id")
        chosen = found[0]
        if chosen["kind"] != KIND:
            raise ConfigError(f"scanner.config_ref: {chosen['name']!r} is a {chosen['kind']} scanner, not a {KIND} scanner")
        base, source, ident, name = dict(chosen["params"]), "saved", chosen["id"], chosen["name"]
    else:
        base, source, ident, name = dict(s.params or {}), "inline", None, None
        if s.overrides:
            raise ConfigError("scanner.overrides only go with config_ref; write them into scanner.params")
    overrides = dict(s.overrides)
    if s.timeframe is not None:
        overrides["timeframe"] = s.timeframe
    try:
        params = kind.clean({**base, **overrides})
    except ValueError as exc:
        raise ConfigError(f"scanner: {exc}") from None
    if params["timeframe"] not in SCANNER_TIMEFRAMES:
        raise ConfigError(f"scanner timeframe {params['timeframe']} is not supported; use one of {', '.join(SCANNER_TIMEFRAMES)}")
    if not any(params[t] for t in traded):
        raise ConfigError(none_traded)
    if params["provisional"]:
        raise ConfigError("confirmed signals only: the scanner must not give provisional ones")
    return {"source": source, "id": ident, "name": name, "saved": base, "overrides": overrides, "params": params}


def volume_timeframe(p: dict) -> str | None:
    """The shorter candles the scanner (its effective ``params``) estimates volume from, or None."""
    if not (p["volume_dominance"] or p["volume_distribution"]):
        return None
    tf = analysis_timeframe(p["timeframe"], VOLUME[p["timeframe"]], available())
    return None if tf == p["timeframe"] else tf


def check_pair(scanner_tf: str, execution_tf: str, overnight: bool) -> None:
    """The scanner's candles must be the execution candles or made of them."""
    s, x = TIMEFRAMES[scanner_tf], TIMEFRAMES[execution_tf]
    if x > s:
        raise ConfigError(f"execution candles ({execution_tf}) can't be longer than the scanner's ({scanner_tf})")
    if s < DAY_MIN and s % x:
        raise ConfigError(f"{scanner_tf} scanner candles aren't made of whole {execution_tf} execution candles")
    if not overnight and x >= DAY_MIN:
        raise ConfigError("intraday trading needs intraday execution candles")


def fingerprint(snapshot: dict) -> str:
    return json.dumps(snapshot, sort_keys=True, default=str)
