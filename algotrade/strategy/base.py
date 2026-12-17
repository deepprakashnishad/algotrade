"""Strategy interface. Strategies only see market data and emit Signals; they never
talk to the broker. No concrete entry/exit rules live in this package."""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Iterable, Protocol

from ..clock import Clock
from ..marketdata.store import MarketDataStore
from ..models import MIS, Candle, Direction, Instrument, Tick
from ..codec import saved
from ..timeframes import Timeframe, TradingProfile, parse_profile
from .options import EquityExecution, ExecutionSpec
from .stops import StopSpec, Target


@saved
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
    product: str = MIS  # MIS: squared off today. CNC: may be held overnight.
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
    product: str = MIS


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
    # ``timeframe`` is a role ("TREND", "PULLBACK", "EXECUTION") or minutes
    def candles(self, token: int, timeframe: int | str, n: int | None = None,
                include_forming: bool = False) -> list[Candle]:
        return self._store.candles(token, self._minutes(timeframe), n, include_forming)

    def forming(self, token: int, timeframe: int | str) -> Candle | None:
        return self._store.forming(token, self._minutes(timeframe))

    def _minutes(self, timeframe: int | str) -> int:
        return self._strategy.minutes(timeframe) if isinstance(timeframe, str) else timeframe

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
            product=self._strategy.product,
            meta=meta,
        )


SignalOut = Signal | Iterable[Signal] | None


class Strategy(ABC):
    """Subclass and override ``on_candle`` and/or ``on_tick``.

    - ``roles``: the candles the strategy needs, as roles: ("TREND", "PULLBACK",
      "EXECUTION"), some of them, or just one. The trading profile from the config
      says which timeframe each role is, so the same strategy runs on any profile.
      With a single role, ``timeframe`` in the config can replace the profile's
      candle. Only *completed* candles reach ``on_candle``; compare
      ``candle.timeframe`` with ``self.minutes("EXECUTION")``. Use
      ``ctx.forming(token, "EXECUTION")`` to peek at the live one.
    - ``history_candles``: completed candles each role needs before trading.
    - ``version``: change it when the rules change. The journal stores it.
    - ``shared_params``: parameters that must be the same on every profile.
    - The profile also decides whether positions may be held overnight.
    - ``timeframes``: the resulting candle lengths in minutes.
    - ``tick_based``: set True to receive ``on_tick`` for every tick on ``tokens``.
    - ``windows``: list of (start, end) times when this strategy may emit entries.
      The global session window still applies on top. Default: the profile's
      first_entry and last_entry.
    """

    roles: tuple[str, ...] = ()
    timeframes: tuple[int, ...] = ()
    tick_based: bool = False
    shared_params: tuple[str, ...] = ()
    version: str = "1"  # change it when the rules change: it is stored with every trade
    journal_id: str = ""  # name in the journal; default: the name in the config
    own_journal: bool = False  # True: writes its own journal rows and has its own replay
    default_execution: ExecutionSpec = EquityExecution()

    def __init__(self, name: str, tokens: list[int], params: dict | None = None,
                 windows: list[tuple[time, time]] | None = None):
        self.name = name
        self.tokens = list(tokens)
        self.params = dict(params or {})
        chosen, timeframe = self.params.pop("profile", None), self.params.pop("timeframe", None)
        if chosen is None and self.roles:
            chosen = "scalping"
        self.profile: TradingProfile | None = parse_profile(chosen) if isinstance(chosen, (str, dict)) else chosen
        self.role_timeframes: dict[str, Timeframe] = {}
        if self.roles:
            self.role_timeframes = self.profile.validate().timeframes_for(self.roles, timeframe)
            self.timeframes = tuple(sorted(tf.minutes for tf in self.role_timeframes.values()))
            windows = windows or [(time.fromisoformat(self.profile.first_entry),
                                   time.fromisoformat(self.profile.last_entry))]
        self.windows = windows or []

    def minutes(self, role: str) -> int:
        """Candle length of a role, the key used by candles and ``ctx``."""
        return self.role_timeframes[role].minutes

    @property
    def overnight(self) -> bool:
        return self.profile is not None and self.profile.overnight

    @property
    def product(self) -> str:
        return self.profile.product if self.profile else MIS

    @classmethod
    def history_candles(cls, params: dict) -> dict[str, int]:
        """Completed candles of history to load per role."""
        return {role: 250 for role in cls.roles}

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
        return {"strategy": self.name, "profile": self.profile.name if self.profile else "",
                "timeframes": {role: str(tf) for role, tf in self.role_timeframes.items()},
                "monitored": len(self.tokens), "active_setups": 0, "stocks": [], "shadow": {}}
