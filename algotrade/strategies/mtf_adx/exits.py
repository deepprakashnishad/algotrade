"""R-multiple profit management. Pure logic: it is told prices (ticks, or bar
extremes in replay) and completed-candle momentum, and answers with actions.
Stop-loss *execution* is not here: real stops rest at the broker (protective SL
order) and shadow stops are simulated by the virtual book.

All R levels come from the ACTUAL fill price and the initial stop:
    initial_risk = entry - initial_stop        (BUY)
    nR           = entry + n * initial_risk

Note: extending beyond 3R can end with a realized result below 3R (reversal,
momentum exit, stop execution or slippage). That is a property of the baseline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ...codec import saved


@dataclass
class Action:
    kind: str  # MOVE_STOP | EXIT
    reason: str
    level: float | None = None


@saved
@dataclass
class Excursion:
    entry: float
    risk: float
    sign: int
    entry_time: datetime
    mfe_price: float = 0.0
    mae_price: float = 0.0
    milestones: dict[int, float] = field(default_factory=dict)  # R -> seconds after entry

    def __post_init__(self):
        self.mfe_price = self.mae_price = self.entry

    def update(self, high: float, low: float, now: datetime) -> None:
        fav, adv = (high, low) if self.sign > 0 else (low, high)
        if (fav - self.mfe_price) * self.sign > 0:
            self.mfe_price = fav
        if (adv - self.mae_price) * self.sign < 0:
            self.mae_price = adv
        r = self.r(self.mfe_price)
        for n in (1, 2, 3, 4, 5):
            if r >= n - 1e-9 and n not in self.milestones:
                self.milestones[n] = (now - self.entry_time).total_seconds()

    def r(self, price: float) -> float:
        return (price - self.entry) * self.sign / self.risk if self.risk > 0 else 0.0

    @property
    def mfe_r(self) -> float:
        return self.r(self.mfe_price)

    @property
    def mae_r(self) -> float:
        return self.r(self.mae_price)


@saved
class ExitPolicy:
    """One policy instance per trade. ``mode`` is one of params.EXIT_MODES."""

    def __init__(self, mode: str, entry: float, initial_stop: float, sign: int, tick: float, entry_time: datetime):
        self.mode = mode
        self.entry = entry
        self.sign = sign
        self.tick = tick
        self.initial_stop = initial_stop
        self.stop = initial_stop
        self.risk = (entry - initial_stop) * sign
        if self.risk <= 0:
            raise ValueError(f"invalid initial risk {self.risk:.4f} (entry {entry}, stop {initial_stop})")
        self.ex = Excursion(entry, self.risk, sign, entry_time)
        self.extending = False
        self.done = False
        self.reached: set[int] = set()
        self.stop_history: list[tuple[str, float, float, str]] = []

    def level(self, n: float) -> float:
        return round(self.entry + self.sign * n * self.risk, 4)

    @property
    def cap_r(self) -> int:
        return {"FIXED_3R": 3, "FIXED_4R": 4}.get(self.mode, 5)

    def _move(self, n_locked: float, now: datetime, reason: str) -> Action | None:
        new = self.level(n_locked)
        if (new - self.stop) * self.sign <= 0:
            return None  # never move a stop backwards
        self.stop_history.append((now.isoformat(timespec="seconds"), self.stop, new, reason))
        self.stop = new
        return Action("MOVE_STOP", reason, new)

    def on_price(self, high: float, low: float, now: datetime,
                 extension_check: Callable[[], tuple[bool, dict]]) -> list[Action]:
        """Process the favourable extreme. For a tick, high == low == price."""
        if self.done:
            return []
        self.ex.update(high, low, now)
        fav = high if self.sign > 0 else low
        r = self.ex.r(fav)
        acts: list[Action] = []
        newly = [n for n in (2, 3, 4, 5) if r >= n - 1e-9 and n not in self.reached]
        for n in newly:
            self.reached.add(n)
            a = self._milestone(n, now, extension_check)
            acts.extend(a)
            if self.done:
                break
        return acts

    def _milestone(self, n: int, now: datetime, extension_check) -> list[Action]:
        m = self.mode
        out: list[Action] = []
        if m.startswith("FIXED_"):
            if n == self.cap_r:
                self.done = True
                out.append(Action("EXIT", f"TARGET_{n}R", self.level(n)))
            return out
        if m == "PROGRESSIVE":
            if n == 5:
                self.done = True
                return [Action("EXIT", "TARGET_5R", self.level(5))]
            lock = {2: 0, 3: 1, 4: 2}[n]
            a = self._move(lock, now, "BREAKEVEN" if lock == 0 else f"LOCK_{lock}R")
            return [a] if a else []
        # EXTEND_3R_5R / EXTEND_PROTECT_1R
        if n == 2:
            return []
        if n == 3:
            ok, cond = extension_check()
            self.extension_at_3r = cond
            if not ok:
                self.done = True
                return [Action("EXIT", "TARGET_3R", self.level(3))]
            self.extending = True
            if m == "EXTEND_PROTECT_1R":
                a = self._move(1, now, "LOCK_1R")
                if a:
                    out.append(a)
            return out
        if n == 4 and self.extending:
            a = self._move(2, now, "LOCK_2R")
            return [a] if a else []
        if n == 5:
            self.done = True
            return [Action("EXIT", "TARGET_5R", self.level(5))]
        return out

    def on_candle(self, extension_ok: bool) -> list[Action]:
        """Completed 2m candle while the trade is open: an extended trade exits
        when momentum is no longer valid."""
        if self.done or not self.extending:
            return []
        if not extension_ok:
            self.done = True
            return [Action("EXIT", "MOMENTUM_LOST")]
        return []

    def stop_reason(self) -> str:
        if (self.stop - self.initial_stop) * self.sign <= 0:
            return "STOP_LOSS"
        if abs(self.stop - self.entry) < self.tick / 2:
            return "BREAKEVEN_STOP"
        return "PROFIT_LOCK_STOP"
