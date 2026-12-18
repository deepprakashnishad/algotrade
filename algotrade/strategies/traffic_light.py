"""Traffic Light (Power of Stocks): two consecutive candles of opposite colour make a
range; a break above it buys, a break below it sells, with the stop at the other end.

Rules, sources and assumptions: docs/traffic-light.md. Every ``Assumption`` there is
a decision made here, not something the source was seen to say.

The strategy hunts for a setup on a ``_Chart``. In direct mode that is the chart of
the instrument itself. In option mode a break there selects a contract and starts a
second hunt on the chart of its premium.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field, fields
from datetime import date, datetime, time, timedelta

from ..models import Candle, Direction, Instrument
from ..strategy.base import Strategy, StrategyContext
from ..strategy.options import NoContract, OptionExecution
from ..strategy.stops import PriceRef, StructureStop, Target
from ..timeframes import DAY_MIN, Timeframe, TradingProfile

log = logging.getLogger("algotrade.strategy.traffic_light")

ATR_PERIOD = 14
CHART_BEFORE, CHART_MAX = 8, 375  # candles kept for drawing a setup: before its pair, and in total
EXIT_EVENT = {"STOP": "STOP_LOSS_HIT", "TARGET": "TARGET_HIT"}


# ------------------------------------------------------------------ settings
@dataclass(frozen=True)
class Limit:
    """A distance given as points, percent of the price, rupees or multiples of ATR."""

    unit: str
    value: float

    UNITS = ("points", "percent", "money", "atr")

    @classmethod
    def parse(cls, name: str, raw, units: tuple[str, ...] = UNITS) -> "Limit | None":
        if raw is None:
            return None
        if not isinstance(raw, dict) or len(raw) != 1 or next(iter(raw)) not in units:
            raise ValueError(f"{name} must be a table with one of {', '.join(units)}, for example {{ points = 100 }}")
        unit, value = next(iter(raw.items()))
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"{name}.{unit} must be a number that isn't negative")
        return cls(unit, float(value))

    def points(self, price: float, units: int, atr: float | None) -> float | None:
        """None: not known yet (ATR without enough candles)."""
        if self.unit == "percent":
            return price * self.value / 100
        if self.unit == "money":
            return self.value / units
        if self.unit == "atr":
            return None if atr is None else atr * self.value
        return self.value


LIMITS = ("minimum_range", "maximum_range", "maximum_stop_loss")


@dataclass(frozen=True)
class TrafficLightParams:
    enabled: bool = True
    setup_timeframe: str | None = None
    execution_timeframe: str | None = None
    breakout_confirmation: str = "intrabar"
    breakout_buffer: Limit | None = None
    risk_reward_ratio: float = 2.0
    ignore_opening_candle: bool | str = "auto"
    setup_replacement_policy: str = "keep_first"
    setup_expiry_candles: int = 0
    minimum_range: Limit | None = None
    maximum_range: Limit | None = None
    maximum_stop_loss: Limit | None = None
    max_trades_per_day: int = 1
    max_consecutive_losses: int = 3
    max_losses_per_day: int = 0
    max_daily_loss: float = 0.0
    quantity: int | None = None
    setup_start_time: time | None = None
    entry_start_time: time | None = None
    entry_end_time: time | None = None
    timeframe_fallback_enabled: bool = False
    fallback_after_trades: int = 2
    fallback_setup_timeframe: str = "5m"
    execution_mode: str = "direct"
    option_strike_selection: int = 0
    option_sync_candles: int = 5
    trend_filter_enabled: bool = False
    trend_timeframe: str | None = None
    trend_sma_period: int = 20
    per_symbol: dict = field(default_factory=dict)

    @classmethod
    def parse(cls, raw: dict) -> "TrafficLightParams":
        raw = {k: v for k, v in raw.items() if k not in ("profile", "timeframe", "db_path")}
        known = {f.name: f for f in fields(cls)}
        unknown = sorted(set(raw) - set(known))
        if unknown:
            raise ValueError(f"unknown settings {unknown}")
        for name in LIMITS:
            raw[name] = Limit.parse(name, raw.get(name))
        raw["breakout_buffer"] = Limit.parse("breakout_buffer", raw.get("breakout_buffer"), ("points", "percent"))
        for name in ("setup_start_time", "entry_start_time", "entry_end_time"):
            if isinstance(raw.get(name), str):
                raw[name] = time.fromisoformat(raw[name])
        for symbol, own in raw.get("per_symbol", {}).items():
            extra = sorted(set(own) - {*LIMITS, "quantity"})
            if extra:
                raise ValueError(f"per_symbol.{symbol}: only {', '.join((*LIMITS, 'quantity'))} can differ, not {extra}")
        raw["per_symbol"] = {symbol: {k: Limit.parse(k, v) if k in LIMITS else v for k, v in own.items()}
                             for symbol, own in raw.get("per_symbol", {}).items()}
        p = cls(**raw)
        p._check()
        return p

    def _check(self) -> None:
        for name, allowed in (("breakout_confirmation", ("intrabar", "candle_close")),
                              ("setup_replacement_policy", ("keep_first", "replace")),
                              ("execution_mode", ("direct", "option_buying")),
                              ("ignore_opening_candle", ("auto", True, False))):
            if getattr(self, name) not in allowed:
                raise ValueError(f"{name} must be one of {list(allowed)}")
        for name in ("enabled", "timeframe_fallback_enabled", "trend_filter_enabled"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be true or false")
        for name, low in (("setup_expiry_candles", 0), ("max_trades_per_day", 0), ("max_consecutive_losses", 0),
                          ("max_losses_per_day", 0), ("fallback_after_trades", 1), ("option_sync_candles", 2),
                          ("trend_sma_period", 1)):
            value = getattr(self, name)
            if type(value) is not int or value < low:
                raise ValueError(f"{name} must be a whole number from {low}")
        if type(self.option_strike_selection) is not int:
            raise ValueError("option_strike_selection must be a whole number: 0 is at the money")
        if isinstance(self.risk_reward_ratio, bool) or not self.risk_reward_ratio > 0:
            raise ValueError("risk_reward_ratio must be above 0")
        if isinstance(self.max_daily_loss, bool) or self.max_daily_loss < 0:
            raise ValueError("max_daily_loss must not be negative")
        for q in (self.quantity, *(own.get("quantity") for own in self.per_symbol.values())):
            if q is not None and (type(q) is not int or q < 1):
                raise ValueError("quantity must be a whole number from 1")
        if (self.entry_start_time is None) != (self.entry_end_time is None):
            raise ValueError("set entry_start_time and entry_end_time together")
        if self.entry_start_time and self.entry_start_time >= self.entry_end_time:
            raise ValueError("entry_start_time must be before entry_end_time")
        for own in ({}, *self.per_symbol.values()):
            values = {k: own.get(k, getattr(self, k)) for k in (*LIMITS, "quantity")}
            if self.execution_mode == "direct" and values["quantity"] is None and any(
                    v and v.unit == "money" for k, v in values.items() if k != "quantity"):
                raise ValueError("a limit in money needs quantity")

    def for_symbol(self, symbol: str, name: str):
        return self.per_symbol.get(symbol, {}).get(name, getattr(self, name))


# --------------------------------------------------------------------- state
@dataclass
class Setup:
    token: int
    symbol: str
    minutes: int
    first: Candle
    second: Candle
    confirmed: datetime  # when the second candle completed: the setup exists from here on
    up: float  # first price that counts as a break above, and below
    down: float
    on: str = "UNDERLYING"  # or PREMIUM
    direction: str = ""
    outcome: str = "WAITING"
    reason: str = ""
    events: list[dict] = field(default_factory=list)
    trade: dict = field(default_factory=dict)  # entry, stop, target, exit: filled in as they become known
    parent: str | None = None  # premium setup: the underlying setup behind it
    contract: str | None = None

    @property
    def high(self) -> float:
        return max(self.first.high, self.second.high)

    @property
    def low(self) -> float:
        return min(self.first.low, self.second.low)

    @property
    def range(self) -> float:
        return round(self.high - self.low, 4)

    @property
    def id(self) -> str:
        return f"{self.token}-{self.minutes}m-{self.confirmed:%Y%m%d%H%M}"

    def facts(self) -> dict:
        return {"id": self.id, "on": self.on, "symbol": self.symbol, "timeframe": f"{self.minutes}m",
                "first_candle": self.first.start.isoformat(), "second_candle": self.second.start.isoformat(),
                "pair": f"{_colour(self.first)}-{_colour(self.second)}", "confirmed": self.confirmed.isoformat(),
                "range_high": self.high, "range_low": self.low, "range": self.range, "buy_above": self.up,
                "sell_below": self.down if self.on == "UNDERLYING" else None, "direction": self.direction,
                "parent": self.parent, "contract": self.contract}


@dataclass
class _Chart:
    """Where a setup is looked for."""

    inst: Instrument
    minutes: int
    since: datetime  # only pairs completed after this count
    on: str = "UNDERLYING"
    seen_from: datetime | None = None  # premium: candles from before were not watched from their start
    deadline: datetime | None = None
    setup: Setup | None = None
    parent: Setup | None = None


@dataclass
class _Stock:
    inst: Instrument
    chart: _Chart
    day: date
    state: str = "SEARCHING"
    premium: _Chart | None = None
    trade: Setup | None = None  # the setup of the open position or order
    trades: int = 0
    losses: int = 0
    losses_in_a_row: int = 0
    net: float = 0.0
    lock: str = ""
    ignored: int = 0  # pairs passed over while an earlier setup waited
    last: Setup | None = None  # the last one that ended, for the dashboard
    redraw: list[Setup] = field(default_factory=list)  # ended inside a candle that wasn't complete yet


def _colour(c: Candle) -> str:
    return "green" if c.close > c.open else "red" if c.close < c.open else "doji"


def _average_range(candles: list[Candle]) -> float | None:
    """Simple average of the true range of the last 14 candles."""
    if len(candles) < ATR_PERIOD + 1:
        return None
    last = candles[-ATR_PERIOD - 1:]
    return sum(max(c.high, p.close) - min(c.low, p.close) for p, c in zip(last, last[1:])) / ATR_PERIOD


# ------------------------------------------------------------------ strategy
class TrafficLightStrategy(Strategy):
    """Traffic Light — Power of Stocks. See the module docstring."""

    display_name = "Traffic Light — Power of Stocks"
    version = "1.0"
    journal_id = "traffic-light"
    roles = ("PULLBACK", "EXECUTION")  # setup candle and entry candle; TREND only with the trend filter
    tick_based = True
    replay_bar = 1  # minutes: the price path inside a setup candle matters
    single_timeframe = True  # ``timeframe`` sets the setup and the execution candle

    def __init__(self, name, tokens, params=None, windows=None):
        p = self.p = TrafficLightParams.parse(params or {})
        if p.entry_start_time:
            windows = [(p.entry_start_time, p.entry_end_time)]
        super().__init__(name, tokens, params, windows)
        self.watchlist = list(tokens)
        self.setup_minutes = self.minutes("PULLBACK")
        self.stocks: dict[int, _Stock] = {}
        self.journal = None
        self.replaying = False
        self.session_open = time(9, 15)
        self.window_end = max(b for _, b in self.windows)

    # ---- configuration -------------------------------------------------------
    @classmethod
    def choose_timeframes(cls, profile: TradingProfile, params: dict, timeframe: str | None) -> dict[str, Timeframe]:
        p = TrafficLightParams.parse(params)
        if timeframe and (p.setup_timeframe or p.execution_timeframe):
            raise ValueError("set either timeframe, or setup_timeframe and execution_timeframe")
        setup = Timeframe(timeframe or p.setup_timeframe or str(profile.pullback))
        # A profile's execution candle that doesn't fit into the setup candle isn't used.
        fits = profile.execution.minutes <= setup.minutes and setup.minutes % profile.execution.minutes == 0
        execution = Timeframe(timeframe or p.execution_timeframe or str(profile.execution if fits else setup))
        out = {"PULLBACK": setup, "EXECUTION": execution}
        if setup.minutes >= DAY_MIN:
            raise ValueError(f"setup candles must be shorter than a day, not {setup}")
        if execution.minutes > setup.minutes or setup.minutes % execution.minutes:
            raise ValueError(f"the execution candle ({execution}) must fit into the setup candle ({setup})")
        if p.trend_filter_enabled:
            out["TREND"] = Timeframe(p.trend_timeframe or str(profile.trend))
            if out["TREND"].minutes <= setup.minutes:
                raise ValueError(f"the trend candle ({out['TREND']}) must be longer than the setup candle ({setup})")
        if p.timeframe_fallback_enabled:
            out["FALLBACK"] = Timeframe(p.fallback_setup_timeframe)
            if not setup.minutes < out["FALLBACK"].minutes < DAY_MIN or out["FALLBACK"].minutes % execution.minutes:
                raise ValueError(f"fallback_setup_timeframe ({out['FALLBACK']}) must be longer than the setup candle")
        return out

    @classmethod
    def history_candles(cls, params: dict) -> dict[str, int]:
        p = TrafficLightParams.parse(params)
        own = [limit for s in p.per_symbol.values() for limit in s.values()]
        atr = any(isinstance(x, Limit) and x.unit == "atr"
                  for x in (p.minimum_range, p.maximum_range, p.maximum_stop_loss, *own))
        candles = ATR_PERIOD + 3 if atr else 0
        return {"PULLBACK": candles, "EXECUTION": 0, "FALLBACK": candles,
                "TREND": p.trend_sma_period if p.trend_filter_enabled else 0}

    def configure_runtime(self, runtime: dict) -> None:
        self.journal = runtime.get("journal")
        self.replaying = runtime.get("run_mode") == "replay"
        self.session_open = time.fromisoformat(runtime.get("session_open", "09:15"))

    def on_start(self, ctx: StrategyContext) -> None:
        for token in self.watchlist:
            s = self.stocks[token] = self._fresh(ctx, ctx.instrument(token))
            self._restore(s)
            if ctx.has_position(token):
                s.state = "POSITION_OPEN"

    def _fresh(self, ctx: StrategyContext, inst: Instrument) -> _Stock:
        now = ctx.now()
        return _Stock(inst, _Chart(inst, self.setup_minutes, now), now.date())

    def _restore(self, s: _Stock) -> None:
        """Today's trades after a restart, so that a restart can't lift a daily limit."""
        if self.journal is None or self.replaying:
            return
        today, mode = s.day.isoformat(), self.journal.run_mode
        for row in self.journal.query(
                "SELECT outcome, details FROM setups WHERE run_mode=? AND variant=? AND trading_date=? "
                "ORDER BY setup_start", (mode, self.name, today)):
            d = json.loads(row["details"])
            if d.get("stock") != s.inst.key or not d.get("trade"):
                continue
            s.trades += 1
            if d["trade"].get("gross_pnl") is not None:
                self._count_result(s, d["trade"]["gross_pnl"], d["trade"]["net_pnl"])
        s.lock = self._limit_reached(s)
        if s.lock:
            s.state = "DAILY_LOCKED"
        elif self._fallback_due(s):
            s.chart.minutes = self.minutes("FALLBACK")

    # ---- market data -----------------------------------------------------------
    def _find(self, ctx: StrategyContext, token: int) -> tuple[_Stock | None, _Chart | None]:
        s = self.stocks.get(token)
        chart = s.chart if s else None
        if s is None:
            s = next((x for x in self.stocks.values() if x.premium and x.premium.inst.token == token), None)
            chart = s.premium if s else None
        if s is not None and s.day != ctx.now().date():
            self._new_day(ctx, s)
            chart = s.chart if token == s.inst.token else None
        return s, chart

    def _new_day(self, ctx: StrategyContext, s: _Stock) -> None:
        self._drop(ctx, s, "SETUP_EXPIRED", "SESSION_END")
        for setup in s.redraw:
            self._write(ctx, s, setup)
        fresh = self._fresh(ctx, s.inst)
        if s.trade is not None or ctx.has_position(s.inst.token):  # held overnight
            fresh.trade, fresh.state = s.trade, "POSITION_OPEN"
        fresh.last = s.last
        s.__dict__.update(fresh.__dict__)

    def on_candle(self, ctx: StrategyContext, candle: Candle) -> None:
        s, chart = self._find(ctx, candle.token)
        if s is None:
            return
        for setup in [x for x in s.redraw if x.token == candle.token and x.minutes == candle.timeframe]:
            self._write(ctx, s, setup)  # the candle in which it ended is complete now
            s.redraw.remove(setup)
        if chart is None:
            return
        if self.p.breakout_confirmation == "candle_close" and candle.timeframe == self.minutes("EXECUTION") \
                and chart.setup and candle.start >= chart.setup.confirmed:
            self._check_break(ctx, s, chart, candle.close)
            chart = s.chart if candle.token == s.inst.token else s.premium
        if chart is not None and candle.timeframe == chart.minutes:
            self._search(ctx, s, chart, candle)

    def on_tick(self, ctx: StrategyContext, tick) -> None:
        s, chart = self._find(ctx, tick.token)
        if chart is not None and chart.setup is not None and self.p.breakout_confirmation == "intrabar":
            self._check_break(ctx, s, chart, tick.ltp)

    def breakout_levels(self, ctx: StrategyContext, token: int) -> tuple[float | None, float | None]:
        s = self.stocks.get(token)
        if self.p.breakout_confirmation != "intrabar" or s is None or s.chart.setup is None \
                or s.day != ctx.now().date():
            return None, None
        return s.chart.setup.up, s.chart.setup.down

    def on_data_gap(self, ctx: StrategyContext, token: int, timeframe: int, missing: list) -> None:
        s, chart = self._find(ctx, token)
        if chart is not None and chart.setup is not None:
            self._end(ctx, s, chart, "SETUP_EXPIRED", "CANDLES_MISSING")

    # ---- looking for a setup -----------------------------------------------------
    def _search(self, ctx: StrategyContext, s: _Stock, chart: _Chart, candle: Candle) -> None:
        now = ctx.now()
        if s.trade is not None or s.lock or (s.state == "POSITION_OPEN"):
            return
        if now.time() >= self.window_end:
            self._drop(ctx, s, "SETUP_EXPIRED", "ENTRY_WINDOW_CLOSED")
            return
        if s.premium and now >= s.premium.deadline:
            self._give_up(ctx, s, "NO_PREMIUM_BREAKOUT")
            return
        if chart is s.chart and s.premium:
            return  # the signal is already given; the premium chart decides now
        waiting = chart.setup
        expiry = self.p.setup_expiry_candles
        if waiting and expiry and candle.start >= waiting.confirmed + timedelta(minutes=(expiry - 1) * chart.minutes):
            self._end(ctx, s, chart, "SETUP_EXPIRED", f"NOT_BROKEN_IN_{expiry}_CANDLES")
        if s.state == "POSITION_CLOSED":
            s.state = "SEARCHING"
        pair = self._pair(ctx, chart, candle)
        if pair is None:
            return
        if chart.setup is not None and self.p.setup_replacement_policy == "keep_first":
            s.ignored += 1
            return
        setup = self._setup(chart, *pair)
        s.state = "SETUP_IDENTIFIED"
        self._event(ctx, setup, "SETUP_DETECTED", "")
        why = self._range_problem(ctx, s, setup)
        if why:
            setup.outcome, setup.reason = "SETUP_REJECTED", why
            self._event(ctx, setup, "SETUP_REJECTED", why)
            self._ended(ctx, s, setup)
            s.state = "WAITING_FOR_BREAKOUT" if chart.setup else "SEARCHING"
            return
        if chart.setup is not None:
            self._end(ctx, s, chart, "SETUP_REPLACED", "NEWER_PAIR")
        chart.setup = setup
        s.state = "WAITING_FOR_BREAKOUT"

    def _pair(self, ctx: StrategyContext, chart: _Chart, candle: Candle) -> tuple[Candle, Candle] | None:
        last = ctx.candles(chart.inst.token, chart.minutes, 2)
        if len(last) < 2 or last[1].start != candle.start:
            return None
        a, b = last
        if b.start - a.start != timedelta(minutes=chart.minutes) or a.start.date() != b.start.date():
            return None  # first candle of the day, or one is missing
        if {_colour(a), _colour(b)} != {"green", "red"}:
            return None
        ignore = self.p.ignore_opening_candle
        if a.start.time() == self.session_open and (chart.minutes == 1 if ignore == "auto" else ignore):
            return None
        if self.p.setup_start_time and a.start.time() < self.p.setup_start_time:
            return None
        if ctx.now() <= chart.since or (chart.seen_from and a.start < chart.seen_from):
            return None
        return a, b

    def _setup(self, chart: _Chart, a: Candle, b: Candle) -> Setup:
        high, low, tick = max(a.high, b.high), min(a.low, b.low), chart.inst.tick_size or 0.05
        buffer = self.p.breakout_buffer
        up = high + (buffer.points(high, 1, None) if buffer else 0.0)
        down = low - (buffer.points(low, 1, None) if buffer else 0.0)
        # The first tradable price strictly beyond the level.
        up, down = (math.floor(up / tick + 1e-6) + 1) * tick, (math.ceil(down / tick - 1e-6) - 1) * tick
        return Setup(chart.inst.token, chart.inst.tradingsymbol, chart.minutes, a.copy(), b.copy(), b.end,
                     round(up, 4), round(down, 4), chart.on, parent=chart.parent.id if chart.parent else None)

    def _limit(self, ctx: StrategyContext, s: _Stock, name: str, setup: Setup, price: float) -> float | None:
        limit: Limit | None = self.p.for_symbol(s.inst.key, name)
        if limit is None:
            return None
        atr = None
        if limit.unit == "atr":
            before = [c for c in ctx.candles(setup.token, setup.minutes, ATR_PERIOD + 8) if c.start < setup.first.start]
            atr = _average_range(before)
        inst = ctx.instrument(setup.token)
        units = (self._quantity(s, setup.on == "PREMIUM") or 1) * inst.lot_size
        return limit.points(price, units, atr)

    def _range_problem(self, ctx: StrategyContext, s: _Stock, setup: Setup) -> str:
        if setup.on == "PREMIUM":
            return ""  # the range limits are about the underlying
        low = self._limit(ctx, s, "minimum_range", setup, setup.second.close)
        high = self._limit(ctx, s, "maximum_range", setup, setup.second.close)
        if low is not None and setup.range < low - 1e-9:
            return "RANGE_TOO_SMALL"
        if high is not None and setup.range > high + 1e-9:
            return "RANGE_TOO_LARGE"
        return ""

    # ---- the break -----------------------------------------------------------------
    def _check_break(self, ctx: StrategyContext, s: _Stock, chart: _Chart, price: float) -> None:
        setup = chart.setup
        if price >= setup.up - 1e-9:
            direction = Direction.BULLISH
        elif price <= setup.down + 1e-9:
            direction = Direction.BEARISH
        else:
            return
        if chart.on == "PREMIUM":
            if chart.deadline and ctx.now() >= chart.deadline:
                return self._give_up(ctx, s, "NO_PREMIUM_BREAKOUT")
            if direction is Direction.BEARISH:
                return self._end(ctx, s, chart, "SETUP_EXPIRED", "PREMIUM_FELL_BELOW_RANGE")
        setup.direction = direction.value
        self._event(ctx, setup, "BREAKOUT_DETECTED", "", price=price)
        stop = setup.low if direction is Direction.BULLISH else setup.high
        why = self._entry_problem(ctx, s, setup, direction, price, abs(price - stop))
        if why:
            self._reject(ctx, s, chart, why)
        elif self.p.execution_mode == "option_buying" and chart.on == "UNDERLYING":
            self._choose_option(ctx, s, setup, direction)
        else:
            self._enter(ctx, s, chart, direction, price, stop)

    def _entry_problem(self, ctx: StrategyContext, s: _Stock, setup: Setup, direction: Direction, price: float,
                       distance: float) -> str:
        if not self.p.enabled:
            return "STRATEGY_DISABLED"
        if not self.in_window(ctx.now().time()):
            return "OUTSIDE_ENTRY_WINDOW"
        furthest = self._limit(ctx, s, "maximum_stop_loss", setup, price)
        if furthest is not None and distance > furthest + 1e-9 and (
                setup.on == "PREMIUM" or self.p.execution_mode == "direct"):
            return "STOP_TOO_FAR"
        if self.p.trend_filter_enabled and setup.on == "UNDERLYING":
            closes = [c.close for c in ctx.candles(s.inst.token, "TREND", self.p.trend_sma_period)]
            if len(closes) < self.p.trend_sma_period:
                return "TREND_UNKNOWN"
            if (closes[-1] - sum(closes) / len(closes)) * direction.sign <= 0:
                return "AGAINST_TREND"
        return ""

    def _quantity(self, s: _Stock, option: bool) -> int | None:
        return self.p.for_symbol(s.inst.key, "quantity") or (1 if option else None)

    def _enter(self, ctx: StrategyContext, s: _Stock, chart: _Chart, direction: Direction, price: float,
               stop: float) -> None:
        setup = chart.setup
        # Measured on the traded price: the engine sets stop, risk and target from the actual fill.
        sig = ctx.signal(
            chart.inst.token, direction, StructureStop(level=stop, ref=PriceRef.TRADED),
            Target(rr=float(self.p.risk_reward_ratio)), quantity=self._quantity(s, chart.on == "PREMIUM"),
            reason=f"{setup.minutes}m range {setup.low:g} to {setup.high:g} broken {'up' if direction.sign > 0 else 'down'}",
            key_anchor=setup.confirmed, setup=setup.id, setup_by=self.name, setup_facts=setup.facts(), settings=self._settings())
        chart.setup, s.trade, s.state = None, setup, "POSITION_OPEN"
        setup.outcome, setup.trade = "IN_TRADE", {"decision_price": price, "stop": stop,
                                                  "direction": "BUY" if direction.sign > 0 else "SELL"}
        s.trades += 1
        self._event(ctx, setup, "ENTRY_TRIGGERED", "", price=price, stop=stop)
        ok, why = ctx.submit(sig)
        if not ok:
            setup.events.pop()
            s.trade, s.trades, setup.trade, chart.setup = None, s.trades - 1, {}, setup
            return self._reject(ctx, s, chart, why)
        if s.trade is setup:  # not closed again already
            self._write(ctx, s, setup)

    def _settings(self) -> dict:
        """What the trade was decided with, next to the trade."""
        skip = ("per_symbol",)
        out = {f.name: getattr(self.p, f.name) for f in fields(self.p) if f.name not in skip}
        return {k: {v.unit: v.value} if isinstance(v, Limit) else v.strftime("%H:%M") if isinstance(v, time) else v
                for k, v in out.items() if v is not None}

    def _choose_option(self, ctx: StrategyContext, s: _Stock, setup: Setup, direction: Direction) -> None:
        try:
            opt = ctx.select_option(s.inst.token, direction, OptionExecution(moneyness=self.p.option_strike_selection))
        except NoContract as exc:
            return self._reject(ctx, s, s.chart, str(exc))
        setup.contract, setup.outcome = opt.tradingsymbol, "OPTION_SIGNAL"
        now, minutes = ctx.now(), s.chart.minutes
        s.chart.setup = None
        self._ended(ctx, s, setup)
        ctx.watch(opt, self.timeframes)
        if opt.token not in self.tokens:
            self.tokens.append(opt.token)
        s.premium = _Chart(opt, minutes, now, "PREMIUM", seen_from=now, parent=setup,
                           deadline=now + timedelta(minutes=minutes * self.p.option_sync_candles))
        s.state = "SEARCHING"

    # ---- endings ---------------------------------------------------------------------
    def _reject(self, ctx: StrategyContext, s: _Stock, chart: _Chart, why: str) -> None:
        self._end(ctx, s, chart, "ENTRY_REJECTED", why)
        if chart.on == "PREMIUM":
            self._stop_premium(s)

    def _end(self, ctx: StrategyContext, s: _Stock, chart: _Chart, outcome: str, reason: str) -> None:
        setup, chart.setup = chart.setup, None
        setup.outcome, setup.reason = outcome, reason
        self._event(ctx, setup, outcome, reason)
        self._ended(ctx, s, setup)
        s.state = "SEARCHING"

    def _ended(self, ctx: StrategyContext, s: _Stock, setup: Setup) -> None:
        s.last = setup
        self._write(ctx, s, setup)
        s.redraw.append(setup)

    def _drop(self, ctx: StrategyContext, s: _Stock, outcome: str, reason: str) -> None:
        if s.chart.setup:
            self._end(ctx, s, s.chart, outcome, reason)
        if s.premium:
            self._give_up(ctx, s, reason)

    def _give_up(self, ctx: StrategyContext, s: _Stock, reason: str) -> None:
        """The premium chart gave no entry."""
        chart = s.premium
        if chart.setup:
            self._end(ctx, s, chart, "SETUP_EXPIRED", reason)
        parent = chart.parent
        parent.outcome, parent.reason = "ENTRY_REJECTED", reason
        self._event(ctx, parent, "ENTRY_REJECTED", reason)
        self._ended(ctx, s, parent)
        self._stop_premium(s)
        s.chart.since, s.state = ctx.now(), "SEARCHING"

    def _stop_premium(self, s: _Stock) -> None:
        if s.premium and s.premium.inst.token in self.tokens:
            self.tokens.remove(s.premium.inst.token)
        s.premium = None

    def on_position_closed(self, ctx: StrategyContext, token: int, net_pnl: float, reason: str, record=None) -> None:
        s = self.stocks.get(token) or next((x for x in self.stocks.values() if x.trade and x.trade.token == token), None)
        if s is None:
            return
        setup, s.trade = s.trade, None
        now = ctx.now()
        s.chart.since = now
        if record is None:  # the entry order was never filled
            s.trades = max(0, s.trades - 1)
            s.state = "SEARCHING"
            if setup:
                setup.trade, setup.outcome, setup.reason = {}, "ENTRY_REJECTED", reason
                self._event(ctx, setup, "ENTRY_REJECTED", reason)
                self._ended(ctx, s, setup)
            self._stop_premium(s)
            return
        s.state = "POSITION_CLOSED"
        self._count_result(s, record.gross_pnl, net_pnl)
        event = EXIT_EVENT.get(reason) or ("SESSION_EXIT" if reason.startswith("SQUAREOFF") else "POSITION_CLOSED")
        lock = self._limit_reached(s)
        switch = not lock and self._fallback_due(s) and s.chart.minutes != self.minutes("FALLBACK")
        if setup:
            risk = abs(record.entry_price - setup.trade["stop"])
            sign = 1 if setup.trade["direction"] == "BUY" else -1
            setup.trade.update(
                entry=record.entry_price, entry_at=record.entry_time.isoformat(), exit=record.exit_price,
                exit_at=record.exit_time.isoformat(), gross_pnl=record.gross_pnl, net_pnl=net_pnl,
                target=round(record.entry_price + sign * risk * self.p.risk_reward_ratio, 4))
            setup.outcome, setup.reason = event, "" if event in EXIT_EVENT.values() else reason
            self._event(ctx, setup, event, setup.reason, price=record.exit_price)
            if lock:
                self._event(ctx, setup, "DAILY_LIMIT_REACHED", lock)
            if switch:
                self._event(ctx, setup, "TIMEFRAME_SWITCHED", f"{self.setup_minutes}m to {self.minutes('FALLBACK')}m")
            self._ended(ctx, s, setup)
        self._stop_premium(s)
        if switch:
            s.chart.minutes = self.minutes("FALLBACK")
        if lock:
            s.lock, s.state = lock, "DAILY_LOCKED"

    # ---- daily limits ------------------------------------------------------------------
    def _count_result(self, s: _Stock, gross: float, net: float) -> None:
        s.net += net
        if gross < 0:
            s.losses += 1
            s.losses_in_a_row += 1
        else:
            s.losses_in_a_row = 0

    def _limit_reached(self, s: _Stock) -> str:
        p = self.p
        if p.max_consecutive_losses and s.losses_in_a_row >= p.max_consecutive_losses:
            return f"{s.losses_in_a_row}_LOSSES_IN_A_ROW"
        if p.max_losses_per_day and s.losses >= p.max_losses_per_day:
            return f"{s.losses}_LOSSES_TODAY"
        if p.max_daily_loss and s.net <= -p.max_daily_loss:
            return "MAX_DAILY_LOSS"
        if p.max_trades_per_day and s.trades >= p.max_trades_per_day:
            return "DAILY_TRADE_LIMIT"
        return ""

    def _fallback_due(self, s: _Stock) -> bool:
        return self.p.timeframe_fallback_enabled and s.trades >= self.p.fallback_after_trades

    # ---- records -------------------------------------------------------------------------
    def _event(self, ctx: StrategyContext, setup: Setup, event: str, reason: str, **values) -> None:
        row = {"at": ctx.now().isoformat(timespec="seconds"), "event": event, "reason": reason, **values}
        setup.events.append(row)
        log.log(logging.DEBUG if self.replaying else logging.INFO, "%s %s %s %s range %g to %g%s %s", self.name, event,
                setup.symbol, setup.id, setup.low, setup.high, f" ({reason})" if reason else "", values or "")

    def _write(self, ctx: StrategyContext, s: _Stock, setup: Setup) -> None:
        if self.journal is None:
            return
        begin = setup.first.start - timedelta(minutes=CHART_BEFORE * setup.minutes)
        ended = datetime.fromisoformat(setup.events[-1]["at"])
        candles = [c for c in ctx.candles(setup.token, setup.minutes, CHART_MAX + CHART_BEFORE, include_forming=True)
                   if begin <= c.start <= ended and c.start.date() >= setup.first.start.date()][:CHART_MAX]
        self.journal.record_setup(
            self.name, setup.token, setup.symbol, setup.confirmed, setup.outcome, [setup.reason] if setup.reason else [],
            {**setup.facts(), "stock": s.inst.key, "version": self.version, "trade": setup.trade, "events": setup.events,
             "candles": [[c.start.isoformat(timespec="minutes"), c.open, c.high, c.low, c.close] for c in candles]},
            self.profile.name)

    def snapshot(self, ctx: StrategyContext) -> dict:
        out = super().snapshot(ctx)
        for row in out["watched"]:
            s = self.stocks.get(row["token"])
            if s is None:
                continue  # the chosen option contract: prices only
            shown = (s.premium.setup if s.premium else None) or s.chart.setup or s.trade
            row["setup"] = {
                "state": s.state, "trades_today": s.trades, "max_trades": self.p.max_trades_per_day,
                "losses_in_a_row": s.losses_in_a_row, "locked": s.lock, "timeframe": f"{s.chart.minutes}m",
                "contract": s.premium.inst.tradingsymbol if s.premium else None,
                "current": shown.facts() if shown else None,
                "last": {"outcome": s.last.outcome, "reason": s.last.reason, "at": s.last.events[-1]["at"]}
                if s.last else None}
        out["active_setups"] = sum(1 for s in self.stocks.values() if s.chart.setup or (s.premium and s.premium.setup))
        return out
