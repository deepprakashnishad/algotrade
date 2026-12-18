"""Settings of Consolidation Liquidity Sweep Reversal (CLSR V1).

Everything a deployment can change is here, with its default; the rules in ``machine.py`` read only
these values. The scanner, execution and pullback tables and the checks of the scanner configuration
are shared with CBC (``consolidation_signals.config``). The rules and the parameters: docs/clsr.md.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

from ..consolidation_signals import config as shared
from ..consolidation_signals.config import ConfigError, Execution, Pullback, Scanner, number, whole

ENTRY_MODELS = ("reversal", "immediate")  # immediate: the baseline, see ``machine``
STOP_MODELS = ("local_structure", "sweep_extreme")
DOMINANCE = ("any", "moderate", "strong")
ALIGNMENT = ("any", "aligned", "not_conflicting")
TRADED = ("bullish_sweep", "bearish_sweep")


@dataclass(frozen=True)
class Structure:
    pivot_left: int = 2           # candles before a swing pivot
    pivot_right: int = 2          # candles after it that must have completed before it is known
    shift_atr: float = 0.05       # the structure-shift close beyond the swing, in execution ATR
    lookback_candles: int = 30    # execution candles before the activation searched for swings


@dataclass(frozen=True)
class Impulse:
    min_atr: float = 0.0          # optional strength filter: reversal impulse in execution ATR; 0 is off


@dataclass(frozen=True)
class Volume:
    min_dominance: str = "any"    # optional: the scanner's volume dominance at least moderate or strong
    alignment: str = "any"        # optional: aligned only, or not conflicting


@dataclass(frozen=True)
class Entry:
    model: str = "reversal"
    lookback: int = 2             # the trigger closes beyond the extremes of this many candles before it
    max_setup_candles: int = 48   # execution candles from activation to the entry decision


@dataclass(frozen=True)
class Risk:
    stop_model: str = "local_structure"
    stop_buffer_atr: float = 0.10
    min_stop_atr: float = 0.25
    max_stop_atr: float = 2.0
    target_rr: float = 3.0
    reward_filter: bool = True    # room to the opposite boundary of the consolidation
    min_available_rr: float | None = None  # None: the target_rr
    max_holding_candles: int | None = None  # execution candles; None: until stop, target or square-off
    quantity: int = 1

    @property
    def available_rr(self) -> float:
        return self.target_rr if self.min_available_rr is None else self.min_available_rr


@dataclass(frozen=True)
class CLSRParams:
    scanner: Scanner = field(default_factory=Scanner)
    execution: Execution = field(default_factory=Execution)
    structure: Structure = field(default_factory=Structure)
    impulse: Impulse = field(default_factory=Impulse)
    pullback: Pullback = field(default_factory=Pullback)
    volume: Volume = field(default_factory=Volume)
    entry: Entry = field(default_factory=Entry)
    risk: Risk = field(default_factory=Risk)

    @classmethod
    def parse(cls, params: dict) -> "CLSRParams":
        """From the ``[strategies.params]`` of a deployment. Unknown names are refused."""
        p = cls(**shared.parse_tables(cls, params, "CLSR"))
        p.check()
        return p

    def check(self) -> None:
        st, e, r, v = self.structure, self.entry, self.risk, self.volume
        shared.raise_first(shared.common_checks(self.scanner, self.execution, self.pullback) + [
            (whole(st.pivot_left) and whole(st.pivot_right) and st.pivot_left >= 1 and st.pivot_right >= 1,
             "structure: pivot_left and pivot_right must be whole numbers of at least 1"),
            (number(st.shift_atr) and st.shift_atr >= 0, "structure.shift_atr must be 0 or more"),
            (whole(st.lookback_candles) and st.lookback_candles >= st.pivot_left + st.pivot_right + 1,
             "structure.lookback_candles must hold at least one pivot: pivot_left + pivot_right + 1"),
            (number(self.impulse.min_atr) and self.impulse.min_atr >= 0, "impulse.min_atr must be 0 (off) or more"),
            (v.min_dominance in DOMINANCE, f"volume.min_dominance must be one of {', '.join(DOMINANCE)}"),
            (v.alignment in ALIGNMENT, f"volume.alignment must be one of {', '.join(ALIGNMENT)}"),
            (e.model in ENTRY_MODELS, f"entry.model must be one of {', '.join(ENTRY_MODELS)}"),
            (whole(e.lookback) and e.lookback >= 1, "entry.lookback must be a whole number of at least 1"),
            (whole(e.max_setup_candles) and e.max_setup_candles >= 1, "entry.max_setup_candles must be at least 1"),
            (r.stop_model in STOP_MODELS, f"risk.stop_model must be one of {', '.join(STOP_MODELS)}"),
            (number(r.stop_buffer_atr) and r.stop_buffer_atr >= 0, "risk.stop_buffer_atr must be 0 or more"),
            (number(r.min_stop_atr) and number(r.max_stop_atr) and 0 < r.min_stop_atr < r.max_stop_atr,
             "risk: 0 < min_stop_atr < max_stop_atr"),
            (number(r.target_rr) and r.target_rr > 0, "risk.target_rr must be above 0"),
            (isinstance(r.reward_filter, bool), "risk.reward_filter must be true or false"),
            (r.min_available_rr is None or (number(r.min_available_rr) and r.min_available_rr > 0),
             "risk.min_available_rr must be above 0, or left out for the target_rr"),
            (r.max_holding_candles is None or (whole(r.max_holding_candles) and r.max_holding_candles >= 1),
             "risk.max_holding_candles must be a whole number of at least 1, or left out"),
            (whole(r.quantity) and r.quantity >= 1, "risk.quantity must be a whole number of at least 1"),
        ])

    def with_scanner(self, effective: dict) -> "CLSRParams":
        sp = effective["params"]
        if (self.volume.min_dominance != "any" or self.volume.alignment != "any") and not sp["volume_dominance"]:
            raise ConfigError("the volume filters need the scanner's volume dominance analysis (volume_dominance = true)")
        return replace(self, scanner=replace(self.scanner, timeframe=sp["timeframe"]))

    def snapshot(self) -> dict:
        return {**asdict(self), "risk": {**asdict(self.risk), "available_rr": self.risk.available_rr}}
