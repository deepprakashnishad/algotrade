"""Settings of Consolidation Breakout Continuation (CBC V1), and the one effective configuration of
the scanner it trades from.

Everything a deployment can change is here, with its default; the rules in ``machine.py`` read only
these values. The scanner, execution and pullback tables and the checks of the scanner configuration
are shared with CLSR (``consolidation_signals.config``). The rules and the parameters: docs/cbc.md.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

from ..consolidation_signals import config as shared
from ..consolidation_signals.config import (DEFAULT_STORE, EXECUTION_TIMEFRAMES, SCANNER_TIMEFRAMES, ConfigError,
                                            Execution, Pullback, Scanner, check_pair, fingerprint, number, whole,
                                            volume_timeframe)

ENTRY_MODELS = ("continuation", "immediate")  # immediate: the baseline, see ``machine``
TRADED = ("breakout", "breakdown")

__all__ = ["CBCParams", "ConfigError", "Scanner", "Execution", "Pullback", "Impulse", "Entry", "Risk", "TRADED",
           "SCANNER_TIMEFRAMES", "EXECUTION_TIMEFRAMES", "ENTRY_MODELS", "DEFAULT_STORE", "effective_scanner",
           "volume_timeframe", "check_pair", "fingerprint"]


@dataclass(frozen=True)
class Impulse:
    min_atr: float = 1.0  # beyond the level, in execution ATR


@dataclass(frozen=True)
class Entry:
    model: str = "continuation"
    lookback: int = 2            # the trigger closes beyond the extremes of this many candles before it
    max_setup_candles: int = 48  # execution candles from activation to the entry decision


@dataclass(frozen=True)
class Risk:
    stop_buffer_atr: float = 0.10
    min_stop_atr: float = 0.25
    max_stop_atr: float = 2.0
    target_rr: float = 3.0
    max_holding_candles: int | None = None  # execution candles; None: until stop, target or square-off
    quantity: int = 1


@dataclass(frozen=True)
class CBCParams:
    scanner: Scanner = field(default_factory=Scanner)
    execution: Execution = field(default_factory=Execution)
    impulse: Impulse = field(default_factory=Impulse)
    pullback: Pullback = field(default_factory=Pullback)
    entry: Entry = field(default_factory=Entry)
    risk: Risk = field(default_factory=Risk)

    @classmethod
    def parse(cls, params: dict) -> "CBCParams":
        """From the ``[strategies.params]`` of a deployment. Unknown names are refused."""
        p = cls(**shared.parse_tables(cls, params, "CBC"))
        p.check()
        return p

    def check(self) -> None:
        e, r = self.entry, self.risk
        shared.raise_first(shared.common_checks(self.scanner, self.execution, self.pullback) + [
            (number(self.impulse.min_atr) and self.impulse.min_atr > 0, "impulse.min_atr must be above 0"),
            (e.model in ENTRY_MODELS, f"entry.model must be one of {', '.join(ENTRY_MODELS)}"),
            (whole(e.lookback) and e.lookback >= 1, "entry.lookback must be a whole number of at least 1"),
            (whole(e.max_setup_candles) and e.max_setup_candles >= 1, "entry.max_setup_candles must be at least 1"),
            (number(r.stop_buffer_atr) and r.stop_buffer_atr >= 0, "risk.stop_buffer_atr must be 0 or more"),
            (number(r.min_stop_atr) and number(r.max_stop_atr) and 0 < r.min_stop_atr < r.max_stop_atr,
             "risk: 0 < min_stop_atr < max_stop_atr"),
            (number(r.target_rr) and r.target_rr > 0, "risk.target_rr must be above 0"),
            (r.max_holding_candles is None or (whole(r.max_holding_candles) and r.max_holding_candles >= 1),
             "risk.max_holding_candles must be a whole number of at least 1, or left out"),
            (whole(r.quantity) and r.quantity >= 1, "risk.quantity must be a whole number of at least 1"),
        ])

    def with_scanner(self, effective: dict) -> "CBCParams":
        return replace(self, scanner=replace(self.scanner, timeframe=effective["params"]["timeframe"]))

    def snapshot(self) -> dict:
        return asdict(self)


def effective_scanner(s: Scanner) -> dict:
    """The scanner configuration a CBC deployment trades from (``consolidation_signals.config``)."""
    return shared.effective_scanner(s, TRADED, "the scanner gives no breakouts or breakdowns, the only signals CBC trades")
