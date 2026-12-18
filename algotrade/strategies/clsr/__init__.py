"""Consolidation Liquidity Sweep Reversal (CLSR V1): reversal entries after the liquidity sweeps of the
Consolidation Opportunity Scanner. Research and replay only. docs/clsr.md"""

from .strategy import CLSRStrategy

__all__ = ["CLSRStrategy"]
