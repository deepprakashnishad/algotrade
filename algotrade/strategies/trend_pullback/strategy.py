"""trend-pullback-v1 as a state machine. One ``_Stock`` per instrument holds the state; one
``Setup`` follows a single impulse from its confirmation to its trade or its end.

    WAITING_FOR_TREND -> WAITING_FOR_IMPULSE -> WAITING_FOR_PULLBACK -> WAITING_FOR_CONFIRMATION
    -> WAITING_FOR_ENTRY -> POSITION_OPEN -> POSITION_CLOSED -> WAITING_FOR_TREND

Decisions are made only when an entry-timeframe candle has completed, after every candle that
completed with it is known. The filters (regime, momentum, ADX, stop distance) are all asked at
one moment, when the structure confirms. So every research variant meets the same setups, and
each setup records what every filter said, switched on or not.

Rules, interpretations and results: docs/trend-pullback.md.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta

from ...market_sessions import NO_GATE
from ...models import Candle, Direction, Instrument
from ...strategy.base import Strategy, StrategyContext
from ...strategy.stops import PriceRef, StructureStop, Target
from ...timeframes import TradingProfile
from . import rules
from .params import TrendPullbackParams, variants
from .rules import Bar, Frame
from .structure import HIGH, LOW, Impulse, Turn, find_turn, last_impulse

log = logging.getLogger("algotrade.strategy.trend_pullback")

WAITING_FOR_TREND = "WAITING_FOR_TREND"
WAITING_FOR_IMPULSE = "WAITING_FOR_IMPULSE"
WAITING_FOR_PULLBACK = "WAITING_FOR_PULLBACK"
WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
WAITING_FOR_ENTRY = "WAITING_FOR_ENTRY"
POSITION_OPEN = "POSITION_OPEN"
POSITION_CLOSED = "POSITION_CLOSED"
WATCH_CANDLES = 50  # how long a missed entry is followed when positions may be held overnight


@dataclass
class Setup:
    direction: Direction
    impulse: Impulse
    created: datetime
    worst: float  # furthest price against the trade since the impulse ended
    regime_at_impulse: str
    stage: str = "IMPULSE"  # furthest one reached: IMPULSE, PULLBACK, CONFIRMED, ORDERED, FILLED
    outcome: str = ""  # INVALIDATED, REJECTED, MISSED or TRADED
    reasons: list[str] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    turn: Turn | None = None
    confirmed: datetime | None = None
    confirmed_candle: datetime | None = None
    features: dict = field(default_factory=dict)  # per role, at the confirmation or else at the end
    checks: dict = field(default_factory=dict)  # what each filter said at the confirmation
    entry: float = 0.0  # intended
    stop: float = 0.0
    target: float = 0.0
    waited: int = 0  # candles since the confirmation
    order_open: bool = False
    order_sessions: list[str] = field(default_factory=list)
    attempts: int = 0
    cancelled: str = ""
    missed: dict = field(default_factory=dict)
    watched: int = 0
    trade: dict = field(default_factory=dict)

    @property
    def sign(self) -> int:
        return self.direction.sign

    @property
    def depth(self) -> float:
        return self.impulse.depth(self.worst)


@dataclass
class _Stock:
    inst: Instrument
    frames: dict[str, Frame]
    day: date
    state: str = WAITING_FOR_TREND
    why: str = ""
    setup: Setup | None = None
    used: datetime | None = None  # end of the last impulse that became a setup
    missed: list[Setup] = field(default_factory=list)
    transitions: deque = field(default_factory=lambda: deque(maxlen=50))

    @property
    def tick(self) -> float:
        return self.inst.tick_size or 0.05


class TrendPullbackStrategy(Strategy):
    display_name = "Trend Pullback"
    version = "1.0"
    journal_id = "trend-pullback-v1"
    roles = rules.ROLES

    def __init__(self, name, tokens, params=None, windows=None):
        self.p = TrendPullbackParams.parse(params or {})
        super().__init__(name, tokens, params, windows)
        self.need = self.history_candles(params or {})
        self.role_of = {self.minutes(r): r for r in self.roles}
        # Orders are sent when a candle completes. An overnight position may have to wait for the
        # next day's entry window, and only a tick says that it has begun.
        self.tick_based = self.overnight
        self.stocks: dict[int, _Stock] = {}
        self._due: set[int] = set()
        self.journal, self.gate, self.replaying = None, NO_GATE, False
        self.session_close = time(15, 30)

    # ---- configuration ---------------------------------------------------------
    @classmethod
    def history_candles(cls, params: dict) -> dict[str, int]:
        """Wilder's smoothing needs about ten periods to forget how it started. The trend
        timeframe gets seven: ten would be twelve years of monthly candles."""
        p = TrendPullbackParams.parse(params)
        least = max(asdict(p.indicators).values()) + p.longest_lookback + 1
        full = max(10 * p.indicators.adx, least)
        return {"TREND": max(7 * p.indicators.adx, least), "PULLBACK": full, "EXECUTION": full}

    @classmethod
    def longest_replay_bar(cls, profile: TradingProfile) -> int | None:
        """Within a day the order of entry, stop and target matters: 1-minute bars. Over days the
        entry candle is fine enough, and years of minutes are not needed."""
        return None if profile.overnight else 1

    @classmethod
    def research_variants(cls, sessions: list[str]) -> dict[str, dict]:
        return variants(sessions)

    @classmethod
    def research_report(cls, runs: dict, folders: dict, market: dict, out) -> str:
        from . import research

        return research.report(runs, folders, market, out)

    def configure_runtime(self, runtime: dict) -> None:
        if runtime.get("run_mode") == "live":
            raise ValueError(f"{self.name}: trend-pullback-v1 is for replays and paper trading only. It has not been "
                             "approved for real money.")
        self.journal = runtime.get("journal")
        self.gate = runtime.get("entry_gate") or NO_GATE
        self.replaying = runtime.get("run_mode") == "replay"

    def on_start(self, ctx: StrategyContext) -> None:
        for token in self.tokens:
            s = self.stocks[token] = _Stock(ctx.instrument(token), self._frames(ctx, token), ctx.now().date())
            if ctx.has_position(token):  # held overnight; its setup is not known any more
                self._to(ctx, s, POSITION_OPEN, "RESUMED")

    def _frames(self, ctx: StrategyContext, token: int) -> dict[str, Frame]:
        out = {}
        for role in self.roles:
            f = out[role] = Frame(self.p, self.need[role])
            for c in ctx.candles(token, role):
                f.update(c)
        return out

    # ---- events ------------------------------------------------------------------
    def on_candle(self, ctx: StrategyContext, candle: Candle) -> None:
        s, role = self.stocks.get(candle.token), self.role_of.get(candle.timeframe)
        if s is None or role is None:
            return
        if s.frames[role].update(candle) is not None and role == "EXECUTION":
            self._due.add(candle.token)

    def on_batch_end(self, ctx: StrategyContext) -> None:
        due, self._due = sorted(self._due), set()
        for token in due:
            self._step(ctx, self.stocks[token])

    def on_tick(self, ctx: StrategyContext, tick) -> None:
        """Overnight profiles only: an order that had to wait for the entry window."""
        s = self.stocks.get(tick.token)
        if s and s.setup and s.state == WAITING_FOR_ENTRY and not s.setup.order_open and self.in_window(ctx.now().time()):
            self._order(ctx, s)

    def on_data_gap(self, ctx: StrategyContext, token: int, timeframe: int, missing: list) -> None:
        s, role = self.stocks.get(token), self.role_of.get(timeframe)
        if s is None or role is None:
            return
        s.frames[role].stale = True  # nothing is looked for until the candles are there
        if s.state == WAITING_FOR_ENTRY:
            self._cancel(ctx, s, "CANDLES_MISSING")
        elif s.setup and s.state != POSITION_OPEN:
            self._end(ctx, s, "INVALIDATED", "CANDLES_MISSING")

    def on_backfill(self, ctx: StrategyContext, token: int) -> None:
        if token in self.stocks:
            self.stocks[token].frames = self._frames(ctx, token)

    # ---- one completed entry candle ------------------------------------------------
    def _step(self, ctx: StrategyContext, s: _Stock) -> None:
        bar = s.frames["EXECUTION"].last
        self._new_day(ctx, s)
        self._follow_missed(s, bar)
        if s.state == WAITING_FOR_ENTRY:
            pos = ctx.position(s.inst.token)
            if pos is None or (pos.state == "ENTERING" and not pos.entry_filled):
                return self._wait_for_entry(ctx, s, bar)
            self._filled(ctx, s)
        if s.state == POSITION_OPEN:
            return self._manage_exit(ctx, s, bar)
        if s.state == POSITION_CLOSED:
            self._to(ctx, s, WAITING_FOR_TREND, "READY")
        self._hunt(ctx, s, bar)

    def _new_day(self, ctx: StrategyContext, s: _Stock) -> None:
        today = ctx.now().date()
        if s.day == today:
            return
        s.day = today
        if self.overnight:
            return  # setups go on, like positions
        for old in s.missed:
            self._write(s, old)
        s.missed = []
        if s.setup and s.state not in (POSITION_OPEN, WAITING_FOR_ENTRY):
            self._end(ctx, s, "INVALIDATED", "SESSION_END")

    def _hunt(self, ctx: StrategyContext, s: _Stock, bar: Bar) -> None:
        direction, why = rules.trend(rules.features(s.frames["TREND"], self.p), self.p)
        if not all(f.ready for f in s.frames.values()):
            direction, why = 0, "INSUFFICIENT_DATA"
        if s.setup and direction != s.setup.sign:
            self._end(ctx, s, "INVALIDATED", f"TREND:{why or 'REVERSED'}")
        if not direction:
            return self._to(ctx, s, WAITING_FOR_TREND, why)
        if s.setup is None:
            self._to(ctx, s, WAITING_FOR_IMPULSE, "BULLISH" if direction > 0 else "BEARISH")
            if not self._find_impulse(ctx, s, direction):
                return
        else:
            s.setup.worst = min(s.setup.worst, bar.low) if direction > 0 else max(s.setup.worst, bar.high)
        self._follow_pullback(ctx, s, bar)

    def _find_impulse(self, ctx: StrategyContext, s: _Stock, sign: int) -> bool:
        imp = last_impulse(s.frames["PULLBACK"].swings.pivots, sign)
        if imp is None or (s.used and imp.end.start <= s.used):
            return False
        if not self.overnight and imp.end.start.date() != ctx.now().date():
            return False  # a move of an earlier day is no setup for today
        since = [b for b in s.frames["EXECUTION"].bars if b.start >= imp.end.end]
        if not since:
            return False
        s.used = imp.end.start
        if self.journal is not None and not self.replaying and self.journal.setup_used(
                self.profile.name, self.name, s.inst.token, imp.end.start):
            return False  # decided before a restart
        worst = min(b.low for b in since) if sign > 0 else max(b.high for b in since)
        s.setup = Setup(Direction.BULLISH if sign > 0 else Direction.BEARISH, imp, ctx.now(), worst,
                        rules.regime(rules.features(s.frames["TREND"], self.p), self.p))
        self._to(ctx, s, WAITING_FOR_PULLBACK, "IMPULSE_CONFIRMED")
        return True

    def _follow_pullback(self, ctx: StrategyContext, s: _Stock, bar: Bar) -> None:
        setup, limits = s.setup, self.p.pullback
        if setup.depth > limits.max_retracement + 1e-9:
            return self._end(ctx, s, "INVALIDATED", "PULLBACK_TOO_DEEP")
        if s.state == WAITING_FOR_PULLBACK and setup.depth >= limits.min_retracement - 1e-9:
            setup.stage = "PULLBACK"
            self._to(ctx, s, WAITING_FOR_CONFIRMATION, "PULLBACK_QUALIFIED")
        if s.state == WAITING_FOR_CONFIRMATION and self._turned(s, bar):
            return self._confirm(ctx, s, bar)
        if (bar.best(setup.sign) - setup.impulse.end.price) * setup.sign > 0:
            self._end(ctx, s, "INVALIDATED", "IMPULSE_EXTENDED" if s.state == WAITING_FOR_PULLBACK
                      else "TREND_RESUMED_WITHOUT_CONFIRMATION")

    def _turned(self, s: _Stock, bar: Bar) -> bool:
        """Has this candle closed beyond the swing that the pullback left behind?"""
        setup, f = s.setup, s.frames["EXECUTION"]
        turn = find_turn(f.swings.pivots, setup.sign, setup.impulse.end.end, setup.worst)
        if turn is None or (bar.close - turn.level.price) * setup.sign <= 0:
            return False
        before = f.ago(1)
        if turn.hold.confirmed != bar.end and before and (before.close - turn.level.price) * setup.sign > 0:
            return False  # it happened earlier, for example while the app was off: never chase it
        setup.turn = turn
        return True

    # ---- the decision --------------------------------------------------------------
    def _confirm(self, ctx: StrategyContext, s: _Stock, bar: Bar) -> None:
        setup, p, sign = s.setup, self.p, s.setup.sign
        setup.stage, setup.confirmed, setup.confirmed_candle = "CONFIRMED", ctx.now(), bar.start
        retest = p.entry.type == "STRUCTURAL_RETEST"
        setup.entry = _round(setup.turn.level.price if retest else bar.close, s.tick, -sign if retest else 0)
        setup.stop = _round(setup.turn.hold.price - sign * p.risk.stop_buffer_atr * bar.atr, s.tick, -sign)
        risk = (setup.entry - setup.stop) * sign
        setup.target = _round(setup.entry + sign * p.exit.target_rr * risk, s.tick, 0)
        fs = setup.features = self._features(s)
        state, modes, rsi = rules.regime(fs["TREND"], p), rules.adx_modes(fs, sign), rules.momentum(fs, sign, p)
        setup.checks = {
            "regime": rules.regime_fits(state, sign), "regime_state": state, "momentum": all(rsi.values()),
            "momentum_parts": rsi, "adx": modes, "risk_atr": round(risk / bar.atr, 4) if bar.atr else None,
            "stop_distance": bool(bar.atr) and 0 < risk <= p.risk.max_stop_atr * bar.atr + 1e-9}
        why = []
        if p.market_regime.enabled and not setup.checks["regime"]:
            why.append(f"REGIME:{state}")
        if p.momentum.enabled and not setup.checks["momentum"]:
            why.append("MOMENTUM")
        if not modes[p.confirmation.adx_mode]:
            why.append("ADX_CONFIRMATION")
        if risk <= 0:
            why.append("INVALID_RISK")
        elif p.risk.stop_distance_filter and not setup.checks["stop_distance"]:
            why.append("STOP_TOO_FAR")
        in_window = self.in_window(ctx.now().time())
        if not self.overnight and not in_window:
            why.append("OUTSIDE_ENTRY_WINDOW")
        if why:
            return self._end(ctx, s, "REJECTED", *why)
        self._to(ctx, s, WAITING_FOR_ENTRY, "STRUCTURE_CONFIRMED")
        if in_window:
            self._order(ctx, s)

    def _features(self, s: _Stock) -> dict:
        return {role: rules.features(f, self.p) for role, f in s.frames.items()}

    @property
    def _expiry(self) -> int:
        """A breakout entry that has to wait for the next day is not chased beyond its first candle."""
        return self.p.entry.expiry_candles if self.p.entry.type == "STRUCTURAL_RETEST" else 1

    def _order(self, ctx: StrategyContext, s: _Stock) -> None:
        setup, p, now = s.setup, self.p, ctx.now()
        why = self._no_longer_valid(s)
        if why:
            return self._end(ctx, s, "MISSED", why)
        retest, timeout = p.entry.type == "STRUCTURAL_RETEST", None
        if retest:
            until = now + timedelta(minutes=self.minutes("EXECUTION") * (self._expiry - setup.waited))
            if not self.overnight:
                until = min(until, datetime.combine(now.date(), max(b for _, b in self.windows), now.tzinfo))
            timeout = max(1.0, (until - now).total_seconds())
        setup.attempts += 1
        session = self.gate.sessions.name_at(now)
        sig = ctx.signal(
            s.inst.token, setup.direction, StructureStop(level=setup.stop, ref=PriceRef.TRADED),
            Target(rr=p.exit.target_rr) if p.exit.type == "FIXED_RR" else None, quantity=p.quantity,
            reason=f"pullback of {setup.depth:.0%} turned at {setup.turn.level.price:g}",
            key_anchor=setup.confirmed + timedelta(microseconds=setup.attempts),
            limit_price=setup.entry if retest else None, entry_timeout_s=timeout,
            limit_through_ticks=p.entry.fill_through_ticks if retest else 0,
            setup=self._id(s, setup), order_session=session, **self._facts(setup))
        setup.order_open, setup.stage = True, "ORDERED"
        setup.order_sessions.append(session)
        ok, why = ctx.submit(sig)
        if not ok and s.setup is setup:
            setup.order_open = False
            self._end(ctx, s, "REJECTED", f"ORDER_REFUSED:{why}")

    def _no_longer_valid(self, s: _Stock) -> str:
        """The primary trend and its regime have to hold until the entry."""
        f = rules.features(s.frames["TREND"], self.p)
        direction, why = rules.trend(f, self.p)
        if direction != s.setup.sign:
            return f"TREND:{why or 'REVERSED'}"
        state = rules.regime(f, self.p)
        if self.p.market_regime.enabled and not rules.regime_fits(state, s.setup.sign):
            return f"REGIME:{state}"
        return ""

    def _wait_for_entry(self, ctx: StrategyContext, s: _Stock, bar: Bar) -> None:
        setup = s.setup
        setup.waited += 1
        if setup.cancelled:
            return  # the broker has still to confirm it
        self._watch(setup, bar, in_time=True)
        why = self._no_longer_valid(s)
        if not why and (bar.worst(setup.sign) - setup.stop) * setup.sign <= 0:
            why = "STOP_BREACHED"
        if not why and setup.waited >= self._expiry:
            why = "ENTRY_EXPIRED"
        if why:
            self._cancel(ctx, s, why)

    def _cancel(self, ctx: StrategyContext, s: _Stock, why: str) -> None:
        if not s.setup.order_open:
            return self._end(ctx, s, "MISSED", why)
        s.setup.cancelled = why
        ctx.exit(s.inst.token, why)  # ends in on_position_closed

    # ---- the position ----------------------------------------------------------------
    def _filled(self, ctx: StrategyContext, s: _Stock) -> None:
        s.setup.order_open, s.setup.stage = False, "FILLED"
        self._to(ctx, s, POSITION_OPEN, "ENTRY_FILLED")

    def _manage_exit(self, ctx: StrategyContext, s: _Stock, bar: Bar) -> None:
        """Only for the two structural exits. Stop, target and square-off belong to the engine."""
        pos, f = ctx.position(s.inst.token), s.frames["EXECUTION"]
        if pos is None or pos.state != "OPEN" or pos.opened_at is None or self.p.exit.type == "FIXED_RR":
            return
        sign, pivots = pos.direction.sign, f.swings.pivots
        if self.p.exit.type == "STRUCTURAL_TRAIL":
            kind, label = (LOW, "HL") if sign > 0 else (HIGH, "LH")
            last = next((x for x in reversed(pivots) if x.kind == kind), None)
            if last and last.label == label and last.start >= pos.opened_at and bar.atr:
                level = _round(last.price - sign * self.p.risk.stop_buffer_atr * bar.atr, s.tick, -sign)
                if (bar.close - level) * sign > 0:
                    ctx.tighten_stop(s.inst.token, level)  # a looser level is refused
            return
        since = [b for b in f.bars if b.start >= pos.opened_at]
        if since:
            best = max(b.high for b in since) if sign > 0 else min(b.low for b in since)
            turn = find_turn(pivots, -sign, since[0].start, best)
            if turn and (bar.close - turn.level.price) * sign < 0:
                ctx.exit(s.inst.token, "OPPOSITE_STRUCTURE")

    def on_position_closed(self, ctx: StrategyContext, token: int, net_pnl: float, reason: str, record=None) -> None:
        s = self.stocks.get(token)
        if s is None:
            return
        setup = s.setup
        if record is None:  # the entry order ended without a fill
            if setup is None:
                return self._to(ctx, s, WAITING_FOR_TREND, reason)
            setup.order_open = False
            if setup.cancelled or not self.overnight or setup.waited >= self._expiry:
                blocked = self.gate.blocked(ctx.now())
                self._end(ctx, s, "MISSED", setup.cancelled or ("MARKET_SESSION_ENDED" if blocked else "ENTRY_EXPIRED"))
            return  # otherwise only the day ended: the order is sent again tomorrow
        if setup is not None:
            if s.state == WAITING_FOR_ENTRY:  # filled and closed within one candle
                self._filled(ctx, s)
            setup.trade = {"entry": record.entry_price, "entry_at": record.entry_time.isoformat(),
                           "exit": record.exit_price, "exit_at": record.exit_time.isoformat(), "exit_reason": reason,
                           "net_pnl": net_pnl}
            setup.outcome = "TRADED"
            self._to(ctx, s, POSITION_CLOSED, reason)
            self._write(s, setup)
            s.setup = None
        self._to(ctx, s, POSITION_CLOSED, reason)

    # ---- entries that were missed -------------------------------------------------------
    def _watch(self, setup: Setup, bar: Bar, in_time: bool) -> None:
        """What the market did after an order. Never mixed with results of trades."""
        m, sign = setup.missed, setup.sign
        if not m:
            m.update(_NOT_YET)
        if (bar.worst(sign) - setup.entry) * sign <= 0 and not (m["touched_in_time"] or m["touched_later"]):
            m["touched_in_time" if in_time else "touched_later"] = True
        m["stop_breached"] |= (bar.worst(sign) - setup.stop) * sign <= 0
        if (bar.best(sign) - setup.target) * sign >= 0 and not (m["touched_in_time"] or m["touched_later"]):
            m["target_without_entry"] = True  # a candle that did both counts as touched

    def _follow_missed(self, s: _Stock, bar: Bar) -> None:
        for setup in list(s.missed):
            self._watch(setup, bar, in_time=False)
            setup.watched += 1
            if setup.missed["target_without_entry"] or setup.missed["stop_breached"] or (
                    setup.watched >= WATCH_CANDLES if self.overnight else bar.end.time() >= self.session_close):
                s.missed.remove(setup)
                self._write(s, setup)

    # ---- endings and records ---------------------------------------------------------------
    def _end(self, ctx: StrategyContext, s: _Stock, outcome: str, *reasons: str) -> None:
        setup = s.setup
        setup.outcome, setup.reasons = outcome, list(reasons)
        setup.features = setup.features or self._features(s)
        self._to(ctx, s, WAITING_FOR_TREND, f"{outcome}:{reasons[0]}")
        s.setup = None
        if outcome == "MISSED" and self.p.entry.type == "STRUCTURAL_RETEST" and setup.attempts:
            if not setup.missed:
                setup.missed.update(_NOT_YET)
            s.missed.append(setup)
        self._write(s, setup)

    def _to(self, ctx: StrategyContext, s: _Stock, state: str, why: str) -> None:
        if s.state == state:
            s.why = why
            return
        event = {"at": ctx.now().isoformat(timespec="seconds"), "from": s.state, "to": state, "reason": why}
        s.transitions.append(event)
        if s.setup is not None:
            s.setup.events.append(event)
        s.state, s.why = state, why
        log.log(logging.DEBUG if self.replaying else logging.INFO, "%s %s %s -> %s (%s)", self.name,
                s.inst.tradingsymbol, event["from"], state, why)

    @staticmethod
    def _id(s: _Stock, setup: Setup) -> str:
        return f"{s.inst.tradingsymbol}-{setup.impulse.end.start:%Y%m%d%H%M}"

    def _facts(self, setup: Setup) -> dict:
        """Everything that was known at the confirmation, for the trade and the setup."""
        return {"impulse": {"start": setup.impulse.start.facts(), "end": setup.impulse.end.facts()},
                "pullback_depth": round(setup.depth, 4), "turn": setup.turn.facts() if setup.turn else None,
                "confirmed": setup.confirmed.isoformat() if setup.confirmed else None,
                "confirmation_candle": setup.confirmed_candle.isoformat() if setup.confirmed_candle else None,
                "confirmation_session": self.gate.sessions.name_at(setup.confirmed) if setup.confirmed else None,
                "intended_entry": setup.entry or None, "intended_stop": setup.stop or None,
                "intended_target": setup.target or None,
                # The end of the impulse stands in the way of the target. Recorded, not a filter.
                "impulse_end_r": round((setup.impulse.end.price - setup.entry) / (setup.entry - setup.stop), 3)
                if setup.entry != setup.stop else None,
                "features": {r: {k: round(v, 4) if isinstance(v, float) else v for k, v in f.items()}
                             for r, f in setup.features.items()}, "checks": setup.checks}

    def _write(self, s: _Stock, setup: Setup) -> None:
        if self.journal is None:
            return
        self.journal.record_setup(
            self.name, s.inst.token, s.inst.tradingsymbol, setup.impulse.end.start, setup.outcome, setup.reasons,
            {"id": self._id(s, setup), "version": self.version, "direction": setup.direction.value,
             "created": setup.created.isoformat(), "created_session": self.gate.sessions.name_at(setup.created),
             "stage": setup.stage, "regime_at_impulse": setup.regime_at_impulse, **self._facts(setup),
             "order_sessions": setup.order_sessions, "missed": setup.missed, "trade": setup.trade,
             "events": setup.events}, self.profile.name)

    def snapshot(self, ctx: StrategyContext) -> dict:
        out = super().snapshot(ctx)
        for row in out["watched"]:
            s = self.stocks.get(row["token"])
            if s is not None:
                row["trend_pullback"] = {
                    "state": s.state, "why": s.why,
                    "regime": rules.regime(rules.features(s.frames["TREND"], self.p), self.p),
                    "transitions": list(s.transitions)[-10:]}
        out["active_setups"] = sum(s.setup is not None for s in self.stocks.values())
        return out


_NOT_YET = {"touched_in_time": False, "touched_later": False, "target_without_entry": False, "stop_breached": False}


def _round(price: float, tick: float, towards: int) -> float:
    """To the tick: up (1), down (-1) or the nearest (0)."""
    n = price / tick
    n = math.ceil(n - 1e-6) if towards > 0 else math.floor(n + 1e-6) if towards < 0 else round(n)
    return round(n * tick, 4)
