"""Compares CBC V1 replayed on the same data: as configured, with each fixed target, and against the
baseline that enters at the next tradable price after the scanner signal.

Written by ``replay --variants all``, with the shared research comparison
(``consolidation_signals.research``): every figure comes from the replay's own trades and the
opportunities the strategy journalled; nothing is estimated. Nothing here picks a variant or calls
one profitable.
"""

from __future__ import annotations

from pathlib import Path

from ..consolidation_signals import research as shared

VARIANTS = {
    "configured": {"description": "CBC V1 as configured", "params": {}},
    **{f"target_{k}r": {"description": f"CBC V1, fixed target {k}R", "params": {"risk": {"target_rr": float(k)}}}
       for k in (2, 3, 4, 5)},
    "baseline": {"description": "Baseline: entry at the next tradable price after the scanner signal, stop beyond the "
                                "breakout level by the same buffer, same stop limits, target and exits",
                 "params": {"entry": {"model": "immediate"}}},
}


def report(runs: dict, folders: dict, market: dict, out: Path) -> str:
    from .strategy import CBCStrategy

    return shared.report(runs, folders, market, out, CBCStrategy)
