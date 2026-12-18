"""Consolidation Liquidity Sweep Reversal (CLSR V1): reversal entries after the liquidity sweeps of the
Consolidation Opportunity Scanner (a failed breakdown: long; a failed breakout: short). Research and
replay only.

The lifecycle (timeframes, the scanner asked on each scanner candle, activation, the execution ATR,
orders, the journal) is shared with CBC: ``consolidation_signals.strategy``. What is CLSR's own: the
signals it trades, its optional volume filters, and its rules on execution candles (``machine``).

Rules and parameters: docs/clsr.md.
"""

from __future__ import annotations

from datetime import datetime

from ...marketdata.candles import candle_end
from ...scanners.consolidation import NEUTRAL, STRONG
from ..consolidation_signals.strategy import ScannerSignalStrategy
from .machine import WAITING, Bar, Reversal, available_rr, immediate, step
from .params import TRADED, CLSRParams


class CLSRStrategy(ScannerSignalStrategy):
    display_name = "Consolidation Liquidity Sweep Reversal"
    version = "CLSR_V1"
    short_name = "CLSR"
    params_class = CLSRParams
    traded = TRADED
    none_traded = "the scanner gives no liquidity sweeps, the only signals CLSR trades"
    # where the price is now: a sweep's price may be outside the range or back through the level;
    # the rules on execution candles decide what that means
    price_only = frozenset({"EXTENDED", "BACK_THROUGH_LEVEL", "OUTSIDE_RANGE"})
    waiting = WAITING
    research_module = ".research"

    @classmethod
    def execution_history(cls, p) -> int:
        return max(super().execution_history(p), p.structure.lookback_candles)

    def new_setup(self, ctx, st, signal, now: datetime) -> Reversal:
        """With the execution candles of the last ``structure.lookback_candles``, all completed by now,
        to find the swings formed during the sweep."""
        before = ctx.candles(st.inst.token, "EXECUTION")[-self.p.structure.lookback_candles:]
        bars = [Bar(c.start, candle_end(c), c.open, c.high, c.low, c.close, c.volume) for c in before]
        return Reversal(signal, st.atr or 0.0, now, bars=bars, first=len(bars))

    def refuse(self, o: Reversal) -> str:
        r, v = o.signal.record, self.p.volume
        if r.get("sweep_extreme") is None:
            return "NO_SWEEP_EXTREME"
        if v.min_dominance != "any" or v.alignment != "any":
            score = r.get("dominance_score")
            if score is None:
                return "VOLUME_DOMINANCE_UNKNOWN"
            if abs(score) <= {"any": 0, "moderate": NEUTRAL, "strong": STRONG}[v.min_dominance]:
                return "VOLUME_WEAK_DOMINANCE"
            if v.alignment == "aligned" and r.get("alignment") != "Aligned" or \
                    v.alignment == "not_conflicting" and r.get("alignment") == "Conflicting":
                return "VOLUME_ALIGNMENT"
        return ""

    def advance(self, o, bar, now):
        return step(o, bar, now, self.p)

    def baseline(self, o, price, at, now):
        return immediate(o, price, at, now, self.p)

    def entry_reason(self, o) -> str:
        return f"CLSR {o.signal.signal} reversal ({self.p.entry.model})"

    def entry_facts(self, o: Reversal) -> dict:
        r, d = o.signal.record, o.decision
        return {"stop_model": "sweep_extreme" if self.p.entry.model == "immediate" else self.p.risk.stop_model,
                "available_rr": available_rr(o, d.close, d.stop), "opposite_boundary": o.opposite,
                "sweep_extreme": o.sweep_extreme, "penetration_atr": r.get("penetration_atr"),
                "sweep_candles": r.get("event_candles"), "first_breach": r.get("first_breach_start"),
                "dominance_score": r.get("dominance_score"), "dominance_class": r.get("dominance_class"),
                "alignment": r.get("alignment"), "confirmation_volume_ratio": r.get("confirmation_volume_ratio"),
                "candles_to_shift": o.shift["candles_after_activation"] if o.shift else None}
