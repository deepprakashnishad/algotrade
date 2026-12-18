"""Consolidation Breakout Continuation (CBC V1): continuation entries after breakouts and breakdowns of
the Consolidation Opportunity Scanner. Research and replay only.

The lifecycle (timeframes, the scanner asked on each scanner candle, activation, the execution ATR,
orders, the journal) is shared with CLSR: ``consolidation_signals.strategy``. What is CBC's own: the
signals it trades and its rules on execution candles (``machine.step``).

Rules and parameters: docs/cbc.md.
"""

from __future__ import annotations

from datetime import datetime

from ..consolidation_signals.strategy import ScannerSignalStrategy
from .machine import WAITING, Opportunity, immediate, step
from .params import TRADED, CBCParams


class CBCStrategy(ScannerSignalStrategy):
    display_name = "Consolidation Breakout Continuation"
    version = "CBC_V1"
    short_name = "CBC"
    params_class = CBCParams
    traded = TRADED
    none_traded = "the scanner gives no breakouts or breakdowns, the only signals CBC trades"
    waiting = WAITING
    research_module = ".research"

    def new_setup(self, ctx, st, signal, now: datetime) -> Opportunity:
        return Opportunity(signal, st.atr or 0.0, now)

    def advance(self, o, bar, now):
        return step(o, bar, now, self.p)

    def baseline(self, o, price, at, now):
        return immediate(o, price, at, now, self.p)

    def entry_reason(self, o) -> str:
        return f"CBC {o.signal.signal} continuation ({self.p.entry.model})"
