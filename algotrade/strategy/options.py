"""Map a signal on an underlying to the option contract to trade.

Bullish -> buy CE, bearish -> buy PE. Strikes are picked relative to the
underlying price (ATM, or N strikes in/out of the money); expiry is the
nearest (or Nth nearest) that has not passed.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from ..codec import saved
from ..models import Direction, Instrument, InstrumentType


@saved
@dataclass(frozen=True)
class EquityExecution:
    """Trade the signal instrument itself. Bearish = intraday short sell (MIS only)."""


@saved
@dataclass(frozen=True)
class OptionExecution:
    """Trade an option on the signal's underlying.

    ``moneyness``: 0 = ATM, +n = n strikes in the money, -n = n strikes out of the money.
    ``expiry_offset``: 0 = nearest expiry, 1 = next, ...
    ``skip_expiry_day``: roll to the next expiry on expiry day (avoids gamma/theta spikes).
    """

    moneyness: int = 0
    expiry_offset: int = 0
    skip_expiry_day: bool = False


ExecutionSpec = EquityExecution | OptionExecution


class NoContract(LookupError):
    pass


class OptionChain:
    def __init__(self, instruments: list[Instrument]):
        self._by_name: dict[str, list[Instrument]] = defaultdict(list)
        for i in instruments:
            if i.is_option and i.expiry is not None:
                self._by_name[i.name].append(i)

    def expiries(self, name: str, today: date) -> list[date]:
        return sorted({i.expiry for i in self._by_name.get(name, []) if i.expiry >= today})

    def select(
        self,
        name: str,
        underlying_price: float,
        direction: Direction,
        spec: OptionExecution,
        today: date,
        strike_step: float | None = None,
    ) -> Instrument:
        expiries = self.expiries(name, today)
        if spec.skip_expiry_day and expiries and expiries[0] == today:
            expiries = expiries[1:]
        if len(expiries) <= spec.expiry_offset:
            raise NoContract(f"no expiry #{spec.expiry_offset} for {name}")
        expiry = expiries[spec.expiry_offset]
        opt_type = InstrumentType.CE if direction is Direction.BULLISH else InstrumentType.PE
        chain = sorted(
            (i for i in self._by_name[name] if i.expiry == expiry and i.instrument_type is opt_type),
            key=lambda i: i.strike,
        )
        if not chain:
            raise NoContract(f"no {opt_type.value} contracts for {name} {expiry}")
        strikes = [i.strike for i in chain]
        atm_idx = min(range(len(strikes)), key=lambda k: (abs(strikes[k] - underlying_price), strikes[k]))
        if strike_step:
            # Use the configured strike interval rather than whatever strikes exist
            # (some chains list wider-spaced far strikes).
            atm = round(underlying_price / strike_step) * strike_step
            # ITM for a call is a lower strike; for a put a higher strike.
            want = atm - spec.moneyness * strike_step if opt_type is InstrumentType.CE else atm + spec.moneyness * strike_step
            for i in chain:
                if abs(i.strike - want) < 1e-6:
                    return i
            raise NoContract(f"strike {want} not listed for {name} {expiry} {opt_type.value}")
        idx = atm_idx - spec.moneyness if opt_type is InstrumentType.CE else atm_idx + spec.moneyness
        if not 0 <= idx < len(chain):
            raise NoContract(f"moneyness {spec.moneyness} out of range for {name} {expiry}")
        return chain[idx]
