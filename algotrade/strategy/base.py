"""Strategy interface. Strategies only see market data and emit Signals; they never
talk to the broker. No concrete entry/exit rules live in this package."""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Iterable, Protocol

from ..clock import Clock
from ..marketdata.store import MarketDataStore
from ..models import Candle, Direction, Instrument, Tick
from .options import EquityExecution, ExecutionSpec
from .stops import StopSpec, Target


@dataclass(frozen=True)
class Signal:
    strategy: str
    token: int  # signal (underlying) instrument
    direction: Direction
    stop: StopSpec
    target: Target | None = None
    execution: ExecutionSpec = field(default_factory=EquityExecution)
    quantity: int | None = None  # shares (equity) or lots (options); None = instrument default
    reason: str = ""
    ts: datetime | None = None  # wall clock when generated
    candle_start: datetime | None = None  # candle that produced it, for de-duplication
    created_ns: int = 0  # monotonic, for latency
    trigger_ns: int = 0  # when the triggering tick/candle arrived
    max_price: float | None = None  # reject/cap the entry beyond this price (max entry slippage)
    limit_price: float | None = None  # passive limit entry at this price (e.g. a retest)
    entry_timeout_s: float | None = None  # overrides execution.entry_timeout_s
    meta: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def key(self) -> str:
        """Identity used to drop duplicate signals (same strategy, instrument,
        direction and bar)."""
        anchor = self.candle_start or self.ts
        return f"{self.strategy}|{self.token}|{self.direction.value}|{anchor.isoformat() if anchor else ''}"


@dataclass(frozen=True)
class PositionView:
    """What a strategy is allowed to know about an open position."""

    strategy: str
    underlying_token: int
    traded: Instrument
    direction: Direction
    qty: int
    entry_price: float  # actual average fill price
    stop: float
    target: float | None
    state: str = "OPEN"  # ENTERING | OPEN | EXITING
    pid: str = ""
    entry_filled: int = 0
    opened_at: datetime | None = None


class ExecutionPort(Protocol):
    """The only hooks strategies have into execution. Implemented by the execution
    engine; a fake implementation is enough to unit-test a strategy."""

    def positions(self, strategy: str | None = None) -> list[PositionView]: ...

    def tighten_stop(self, strategy: str, underlying_token: int, level: float) -> bool: ...

    def exit_position(self, strategy: str, underlying_token: int, reason: str) -> bool: ...

    def submit(self, signal: Signal) -> tuple[bool, str]:
        """Send a signal to execution now; returns (accepted, rejection reason)."""

    def data_fresh(self, token: int) -> tuple[bool, str]:
        """Is the feed connected and is this instrument's data fresh?"""


class StrategyContext:
    def __init__(self, strategy: "Strategy", store: MarketDataStore, clock: Clock, port: ExecutionPort):
        self._strategy = strategy
        self._store = store
        self._clock = clock
        self._port = port
        self.trigger_ns = 0

    # market data (read-only)
    def candles(self, token: int, timeframe: int, n: int | None = None, include_forming: bool = False) -> list[Candle]:
        return self._store.candles(token, timeframe, n, include_forming)

    def forming(self, token: int, timeframe: int) -> Candle | None:
        return self._store.forming(token, timeframe)

    def ltp(self, token: int) -> float | None:
        return self._store.ltp(token)

    def instrument(self, token: int) -> Instrument:
        return self._store.instruments[token]

    def now(self) -> datetime:
        return self._clock.now()

    # positions (read-only view) and stop management
    def positions(self) -> list[PositionView]:
        return self._port.positions(self._strategy.name)

    def has_position(self, token: int) -> bool:
        return any(p.underlying_token == token for p in self.positions())

    def position(self, token: int) -> PositionView | None:
        return next((p for p in self.positions() if p.underlying_token == token), None)

    def submit(self, signal: Signal) -> tuple[bool, str]:
        """Execute a signal immediately (bypasses the strategy-window filter that
        applies to returned signals) and learn whether it was accepted."""
        return self._port.submit(signal)

    def data_fresh(self, token: int) -> tuple[bool, str]:
        return self._port.data_fresh(token)

    def last_tick(self, token: int) -> Tick | None:
        return self._store.ticks.get(token)

    def tighten_stop(self, token: int, level: float) -> bool:
        """For structure/trailing logic driven by the strategy. Loosening is refused."""
        return self._port.tighten_stop(self._strategy.name, token, level)

    def exit(self, token: int, reason: str) -> bool:
        """Strategy-driven exit (an exit rule). Risk/square-off exits don't need this."""
        return self._port.exit_position(self._strategy.name, token, reason)

    def signal(self, token: int, direction: Direction, stop: StopSpec, target: Target | None = None,
               execution: ExecutionSpec | None = None, quantity: int | None = None, reason: str = "",
               candle: Candle | None = None, max_price: float | None = None, limit_price: float | None = None,
               entry_timeout_s: float | None = None, key_anchor: datetime | None = None, **meta) -> Signal:
        return Signal(
            strategy=self._strategy.name,
            token=token,
            direction=direction,
            stop=stop,
            target=target,
            execution=execution or self._strategy.default_execution,
            quantity=quantity,
            reason=reason,
            ts=self._clock.now(),
            candle_start=key_anchor or (candle.start if candle else None),
            created_ns=self._clock.monotonic_ns(),
            trigger_ns=self.trigger_ns,
            max_price=max_price,
            limit_price=limit_price,
            entry_timeout_s=entry_timeout_s,
            meta=meta,
        )


SignalOut = Signal | Iterable[Signal] | None


class Strategy(ABC):
    """Subclass and override ``on_candle`` and/or ``on_tick``.

    - ``timeframes``: candle timeframes (minutes) delivered to ``on_candle``; only
      *completed* candles are delivered. Use ``ctx.forming()`` to peek at the live one.
    - ``tick_based``: set True to receive ``on_tick`` for every tick on ``tokens``.
    - ``windows``: list of (start, end) times when this strategy may emit entries.
      The global session window still applies on top.
    """

    timeframes: tuple[int, ...] = ()
    tick_based: bool = False
    default_execution: ExecutionSpec = EquityExecution()

    def __init__(self, name: str, tokens: list[int], params: dict | None = None,
                 windows: list[tuple[time, time]] | None = None):
        self.name = name
        self.tokens = list(tokens)
        self.params = params or {}
        self.windows = windows or []

    def in_window(self, t: time) -> bool:
        return not self.windows or any(a <= t < b for a, b in self.windows)

    def configure_runtime(self, runtime: dict) -> None:
        """Receives app settings (run_mode, data_dir, charges, session times) before start."""

    def on_start(self, ctx: StrategyContext) -> None:
        """Called once after history is preloaded."""

    def on_candle(self, ctx: StrategyContext, candle: Candle) -> SignalOut:
        return None

    def on_tick(self, ctx: StrategyContext, tick: Tick) -> SignalOut:
        return None

    def on_position_closed(self, ctx: StrategyContext, token: int, net_pnl: float, reason: str,
                           record=None) -> None:
        """Notification only. ``record`` is the TradeRecord with actual fill prices,
        charges, latencies and stop history."""

    def on_batch_end(self, ctx: StrategyContext) -> None:
        """Called after all candles completed by one tick/timer event have been
        delivered, so multi-timeframe logic sees every candle that closed together."""

    def on_data_gap(self, ctx: StrategyContext, token: int, timeframe: int, missing: list) -> None:
        """Candles are missing (feed gap). Indicators may be wrong until backfilled."""

    def on_backfill(self, ctx: StrategyContext, token: int) -> None:
        """Missing candles for ``token`` were backfilled into the store."""

    def on_command(self, ctx: StrategyContext, command: str, args: dict):
        """Commands from the dashboard (run on the event loop thread)."""
        raise ValueError(f"unknown command {command}")

    def snapshot(self, ctx: StrategyContext) -> dict:
        """State for the dashboard (called on the event loop thread)."""
        return {}
