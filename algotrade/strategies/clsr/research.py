"""Compares CLSR V1 replayed on the same data: as configured, with each fixed target, with each stop
model, and against the baseline that enters at the next tradable price after the scanner signal.

Written by ``replay --variants all``, with the shared research comparison
(``consolidation_signals.research``) and CLSR's own breakdowns of each variant: bullish against
bearish sweeps, single- against multi-candle sweeps, sweep penetration, volume dominance and
alignment, the time from reclaim to structure shift, the reward filter and the opposite boundary.
The buckets are fixed in advance, not fitted to the data. Nothing here picks a variant or calls one
profitable.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from statistics import mean, median

from ..consolidation_signals import research as shared

VARIANTS = {
    "configured": {"description": "CLSR V1 as configured", "params": {}},
    **{f"target_{k}r": {"description": f"CLSR V1, fixed target {k}R", "params": {"risk": {"target_rr": float(k)}}}
       for k in (2, 3, 4, 5)},
    "stop_local_structure": {"description": "CLSR V1, stop beyond the pullback extreme",
                             "params": {"risk": {"stop_model": "local_structure"}}},
    "stop_sweep_extreme": {"description": "CLSR V1, stop beyond the sweep extreme",
                           "params": {"risk": {"stop_model": "sweep_extreme"}}},
    "baseline": {"description": "Baseline: entry at the next tradable price after the scanner signal, stop beyond the "
                                "sweep extreme by the same buffer, same stop limits, reward filter, target and exits",
                 "params": {"entry": {"model": "immediate"}}},
}
PENETRATION = ((0.0, 0.25), (0.25, 0.5), (0.5, 1.0), (1.0, None))  # scanner ATR beyond the boundary
SHIFT = ((1, 3), (4, 8), (9, 16), (17, None))                        # execution candles after the activation


def _facts(t: dict) -> dict:
    return (t.get("details") or {}).get("signal") or {}


def _bucket(x, buckets) -> str:
    if x is None:
        return "unknown"
    for lo, hi in buckets:
        if x >= lo and (hi is None or x < hi):
            return f"{lo:g}+" if hi is None else f"{lo:g}-{hi:g}"
    return "unknown"


def _groups(setups: list[dict], trades: list[dict], of_setup, of_trade) -> list[dict]:
    """Opportunities and the results of the trades, per value of a fact."""
    opp, done = defaultdict(int), defaultdict(list)
    for s in setups:
        opp[of_setup(s)] += 1
    for t in trades:
        done[of_trade(t)].append(t)
    return [{"group": k, "opportunities": opp.get(k, 0), **shared.outcome(done.get(k, []))}
            for k in sorted(set(opp) | set(done), key=str)]


def _record(s: dict) -> dict:
    return s["signal"]["record"]


def sections(setups: list[dict], trades: list[dict]) -> dict[str, list[dict]]:
    side = {1: "bullish sweep (long)", -1: "bearish sweep (short)"}
    candles = lambda n: "unknown" if n is None else "single candle" if n == 1 else "multi-candle"
    confirmed = [s for s in setups if any(x["to"] == "ENTRY_READY" for x in s["transitions"])]
    short_of_reward = [s for s in setups if s["reasons"] and s["reasons"][-1] == "INSUFFICIENT_REWARD"]
    shifted = [s["features"]["candles_to_shift"] for s in setups if s["features"].get("candles_to_shift")]

    def reached(t: dict) -> bool | None:
        f, risk = _facts(t), t.get("initial_risk")
        if t.get("mfe_r") is None or not risk or f.get("opposite_boundary") is None:
            return None
        sign = 1 if t["direction"] == "BUY" else -1
        return (t["entry_price"] + sign * t["mfe_r"] * risk - f["opposite_boundary"]) * sign >= 0

    hits = [h for h in map(reached, trades) if h is not None]
    return {
        "direction": _groups(setups, trades, lambda s: side.get(s["signal"]["sign"]),
                             lambda t: side[1 if t["direction"] == "BUY" else -1]),
        "sweep_candles": _groups(setups, trades, lambda s: candles(_record(s).get("event_candles")),
                                 lambda t: candles(_facts(t).get("sweep_candles"))),
        "penetration": _groups(setups, trades, lambda s: _bucket(_record(s).get("penetration_atr"), PENETRATION),
                               lambda t: _bucket(_facts(t).get("penetration_atr"), PENETRATION)),
        "volume_dominance": _groups(setups, trades, lambda s: _record(s).get("dominance_class") or "unknown",
                                    lambda t: _facts(t).get("dominance_class") or "unknown"),
        "volume_alignment": _groups(setups, trades, lambda s: _record(s).get("alignment") or "unknown",
                                    lambda t: _facts(t).get("alignment") or "unknown"),
        "reclaim_to_shift": _groups([s for s in setups if s["features"].get("candles_to_shift")], trades,
                                    lambda s: _bucket(s["features"]["candles_to_shift"], SHIFT),
                                    lambda t: _bucket(_facts(t).get("candles_to_shift"), SHIFT)),
        "shift_timing": [{"opportunities_with_shift": len(shifted), "average_candles": mean(shifted) if shifted else None,
                          "median_candles": median(shifted) if shifted else None}],
        "reward_filter": [{"entries_confirmed": len(confirmed), "refused_insufficient_reward": len(short_of_reward),
                           "rate": len(short_of_reward) / len(confirmed) if confirmed else None}],
        "opposite_boundary": [{"trades_measured": len(hits), "reached_boundary": sum(hits),
                               "boundary_hit_rate": sum(hits) / len(hits) if hits else None}],
    }


def report(runs: dict, folders: dict, market: dict, out: Path) -> str:
    from .strategy import CLSRStrategy

    return shared.report(runs, folders, market, out, CLSRStrategy, sections)
