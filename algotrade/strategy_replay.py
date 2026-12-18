"""Historical replay for any strategy built on ``Strategy``.

The strategy runs unchanged: the same ``StrategyEngine`` and ``StrategyContext``
as live, over a store that shows only what was known at that moment. Orders go to
a virtual book, never to a broker. (MTF_ADX_PULLBACK has shadow variants and its
own state machine, so it has its own replay in ``replay.py``.)

Intrabar order is unknown and never invented. For every bar:

1. At the open: orders and exits decided on the last candle are filled, a stop or
   target the open has jumped over is filled at the open, and a tick strategy gets
   a tick at the open.
   A strategy that names the prices it waits for (``breakout_levels``) then gets a tick
   at the level the bar reached. If it reached both, the one nearer the open comes
   first. The rest of the bar, including its worst price, counts as after the entry.
2. The range: if the bar touches both the stop and the target, the stop is assumed
   and the trade is marked ``ambiguous``. A limit entry fills only if the order was
   still valid at the end of the bar, and earns no target in that bar.
3. At the close: trailing stops have moved (they count from the next bar, unless the
   close is already beyond them), and a tick strategy gets a tick at the close.
4. Candles that end with the bar are delivered to the strategy.

So a tick strategy sees two prices per bar, not the path between them.

Differences from paper trading: every stock is judged on its own. Account limits
(open positions, trades per day, daily loss, exposure, cooldown) are not applied,
and an entry fills at the next open plus slippage instead of a limit order near the
last price. Option trades can't be replayed: there is no option history. An index can't
be traded; with ``index_points`` its signals are followed as if one unit could be
bought at the index level without charges.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

from .alerts import MemoryAlerter
from .clock import IST, FakeClock
from .config import AppConfig
from .execution.charges import round_trip_charges
from .execution.validation import round_to_tick
from .journal import StrategyDB, trade_row
from .market_sessions import BLOCKED, NO_GATE, EntryGate
from .marketdata.candles import SESSION_CLOSE, SESSION_OPEN, bucket_start, candle_end, resample
from .models import CNC, MIS, Candle, Direction, Instrument, Side, Tick, TradeRecord
from .replay import ReplayResult, _Agg, split_samples
from .strategy.base import PositionView, Signal, Strategy
from .strategy.engine import StrategyEngine
from .strategy.instances import Instance
from .strategy.options import EquityExecution, NoContract
from .strategy.stops import InvalidStop, PriceRef, StopTracker
from .timeframes import DAY_MIN

log = logging.getLogger("algotrade.replay")


class ReplayStore:
    """The part of ``MarketDataStore`` a strategy can see, at replay time."""

    def __init__(self, instruments: dict[int, Instrument], timeframes: tuple[int, ...], bar_tf: int, history: int,
                 native: dict[int, dict[int, list[Candle]]]):
        self.instruments = dict(instruments)
        self.tfs = sorted(timeframes)
        self.ticks: dict[int, Tick] = {}
        self._candles = {(t, tf): deque(maxlen=history) for t in instruments for tf in self.tfs}
        self._native = {t: {tf: deque(cs) for tf, cs in native.get(t, {}).items()
                            if tf in self.tfs and (tf != min(self.tfs) or tf >= DAY_MIN)} for t in instruments}
        # Built from the bars: timeframes without ready-made candles, and the forming candle of the others.
        self._aggs = {t: {tf: _Agg(t, tf) for tf in self.tfs if tf >= DAY_MIN or tf % bar_tf == 0}
                      for t in instruments}
        self._forming: dict[tuple[int, int], Candle] = {}
        self._partial: dict[tuple[int, int], datetime] = {}  # first bucket, if the bars start in the middle of it

    # ---- what strategies read ------------------------------------------------
    def timeframes(self, token: int) -> list[int]:
        return list(self.tfs)

    def candles(self, token: int, timeframe: int, n: int | None = None, include_forming: bool = False) -> list[Candle]:
        if (token, timeframe) not in self._candles:
            raise KeyError(f"timeframe {timeframe} not subscribed for token {token}")
        out = list(self._candles[token, timeframe])
        forming = self.forming(token, timeframe) if include_forming else None
        if forming:
            out.append(forming)
        return out if n is None else out[-n:] if n > 0 else []

    def forming(self, token: int, timeframe: int) -> Candle | None:
        c = self._forming.get((token, timeframe))
        return c.copy() if c and self._partial.get((token, timeframe)) != c.start else None

    def ltp(self, token: int) -> float | None:
        t = self.ticks.get(token)
        return t.ltp if t else None

    # ---- driven by the replay ------------------------------------------------
    def _publish(self, c: Candle) -> Candle:
        c.complete = True
        self._candles[c.token, c.timeframe].append(c)
        return c

    def reveal(self, now: datetime) -> list[Candle]:
        """Ready-made candles that are final by ``now``."""
        out = []
        for by_tf in self._native.values():
            for pending in by_tf.values():
                while pending and candle_end(pending[0]) <= now:
                    out.append(self._publish(pending.popleft()))
        return out

    def open_bar(self, bar: Candle) -> list[Candle]:
        """Only the open of ``bar`` is known. Returns candles that ended in a gap."""
        out = []
        for tf, agg in self._aggs[bar.token].items():
            first = agg.cur is None and (bar.token, tf) not in self._partial
            done = agg.open_bucket(bar)
            if tf not in self._native[bar.token]:
                out += [self._publish(c) for c in done]
            if first:
                b = bucket_start(bar.start, tf, SESSION_OPEN, SESSION_CLOSE)
                whole = bar.start == b or (tf >= DAY_MIN and bar.start.date() == b.date() and
                                           bar.start.time() == SESSION_OPEN)
                self._partial[bar.token, tf] = None if whole else b
            self._set_forming(bar.token, tf, agg.cur)
        return out

    def close_bar(self, bar: Candle) -> list[Candle]:
        """The whole bar is known, but candles ending with it are still forming."""
        out = []
        for tf, agg in self._aggs[bar.token].items():
            done = agg.add(bar)
            for c in done:
                c.complete = False
            self._set_forming(bar.token, tf, done[-1] if done else agg.cur)
            if tf not in self._native[bar.token]:
                out += done
        return out

    def complete(self, candles: list[Candle]) -> list[Candle]:
        return [self._publish(c) for c in candles]

    def end_forming(self, now: datetime) -> None:
        for key in [k for k, c in self._forming.items() if candle_end(c) <= now]:
            del self._forming[key]

    def _set_forming(self, token: int, tf: int, c: Candle | None) -> None:
        if c is None:
            self._forming.pop((token, tf), None)
        else:
            self._forming[token, tf] = c


@dataclass
class _Pos:
    pid: str
    sig: Signal
    inst: Instrument
    side: Side
    qty: int
    ts: datetime
    decision: float  # price when the signal was given
    expires: datetime
    tracker: StopTracker | None
    state: str = "ENTERING"  # ENTERING | OPEN | EXITING
    entry: float = 0.0
    entry_ts: datetime | None = None
    high: float = 0.0
    low: float = 0.0
    initial_stop: float | None = None
    exit_reason: str = ""
    exit_reference: float | None = None
    ambiguous: bool = False
    limit_bar: datetime | None = None  # bar in which a limit entry filled
    stop_history: list = field(default_factory=list)

    @property
    def sign(self) -> int:
        return self.side.sign


class VirtualPort:
    """``ExecutionPort`` of a replay: hypothetical fills, one position per stock."""

    def __init__(self, cfg: AppConfig, store: ReplayStore, clock: FakeClock, slippage_ticks: int,
                 index_points: bool = False, gate: EntryGate = NO_GATE):
        self.gate = gate
        self.cfg, self.store, self.clock, self.slip = cfg, store, clock, slippage_ticks
        self.index_points = index_points
        self.pos: dict[int, _Pos] = {}
        self.on_closed: Callable[[_Pos, TradeRecord | None], None] = lambda p, rec: None
        self.rejections: Counter[str] = Counter()
        self.signals = 0
        self.by_session: dict[str, Counter[str]] = defaultdict(Counter)  # session of the signal -> counts
        self.on_session_blocked: Callable[[Signal, str], None] = lambda sig, why: None
        self.blocked = ""
        self.quantity = {ic.symbol: ic.quantity for ic in cfg.instruments}
        self.tick_token: int | None = None  # the stock whose tick is being handled: orders fill at that price
        self.bar_end: datetime | None = None  # set while a bar's range is handled
        self._seen: set[str] = set()
        self._n = 0

    # ---- ExecutionPort -------------------------------------------------------
    def positions(self, strategy: str | None = None) -> list[PositionView]:
        return [PositionView(p.sig.strategy, t, p.inst, p.sig.direction, 0 if p.state == "ENTERING" else p.qty, p.entry,
                             p.tracker.stop if p.tracker else 0.0, p.tracker.target if p.tracker else None, p.state,
                             p.pid, 0 if p.state == "ENTERING" else p.qty, p.entry_ts, p.sig.product)
                for t, p in self.pos.items()]

    def tighten_stop(self, strategy: str, token: int, level: float, reason: str = "STRATEGY") -> bool:
        p = self.pos.get(token)
        if p is None or p.tracker is None:
            return False
        old = p.tracker.stop
        if not p.tracker.tighten(level):
            return False
        self._stop_moved(p, old, reason)
        return True

    def exit_position(self, strategy: str, token: int, reason: str) -> bool:
        p = self.pos.get(token)
        if p is None:
            return False
        if p.state == "ENTERING":
            self._unfilled(p)
        elif p.state == "OPEN":
            p.state, p.exit_reason, p.exit_reference = "EXITING", f"STRATEGY:{reason}", self.store.ltp(token)
            if self.tick_token == token:
                self._exit(p, self.store.ltp(token), p.exit_reason)
        return True

    def data_fresh(self, token: int) -> tuple[bool, str]:
        return True, ""

    def select_option(self, token: int, direction: Direction, spec) -> Instrument:
        raise NoContract("options can't be replayed: there is no option history")

    def watch(self, instrument: Instrument, timeframes: tuple[int, ...]) -> None:
        raise NoContract("a replay can't add instruments")

    def submit(self, sig: Signal) -> tuple[bool, str]:
        why = self._enter(sig)
        self.count_signal(sig)
        if why:
            self.reject(sig, why)
            log.debug("signal %s rejected: %s", sig.key, why)
        return not why, why

    def count_signal(self, sig: Signal) -> None:
        self.signals += 1
        self.by_session[self.gate.sessions.name_at(sig.ts or self.clock.now())]["signals"] += 1

    def reject(self, sig: Signal, why: str) -> None:
        self.rejections[why] += 1
        counts = self.by_session[self.gate.sessions.name_at(sig.ts or self.clock.now())]
        counts["rejected"] += 1
        if why.startswith(BLOCKED):
            counts["session_blocked"] += 1
            self.on_session_blocked(sig, why)

    def _enter(self, sig: Signal) -> str:
        if sig.key in self._seen:
            return "duplicate signal"
        self._seen.add(sig.key)
        now, s = self.clock.now(), self.cfg.session
        inst, price = self.store.instruments.get(sig.token), self.store.ltp(sig.token)
        if inst is None or price is None:
            return "no price for signal instrument"
        if self.blocked:
            return self.blocked
        if self.gate.blocked(now):
            return self.gate.blocked(now)
        if not s.first_entry <= now.time() < s.last_entry:
            return "outside the session's entry window"
        if sig.token in self.pos:
            return "averaging disabled: a position or order already exists for this instrument"
        if not isinstance(sig.execution, EquityExecution):
            return "options can't be replayed: there is no option history"
        if inst.is_index and not self.index_points:
            return "an index can't be traded directly"
        side = Side.BUY if sig.direction is Direction.BULLISH else Side.SELL
        if sig.product != MIS and not (sig.product == CNC and side is Side.BUY):
            return "only bought shares can be held overnight"
        try:
            tracker = StopTracker(sig.stop, price, side.sign, sig.target)
        except InvalidStop:
            return "the stop or target is on the wrong side of the price"
        if sig.max_price is not None and (price - sig.max_price) * side.sign > 1e-9:
            return "price beyond max entry price"
        if sig.min_price is not None and (sig.min_price - price) * side.sign > 1e-9:
            return "price short of min entry price"
        timeout = timedelta(seconds=sig.entry_timeout_s or self.cfg.execution.entry_timeout_s)
        self._n += 1
        qty = (sig.quantity or self.quantity.get(inst.key, 1)) * inst.lot_size
        p = _Pos(f"R{self._n:05d}", sig, inst, side, qty, now, price, max(now, self.bar_end or now) + timeout,
                 tracker if sig.stop.ref is PriceRef.UNDERLYING else None)
        self.pos[sig.token] = p
        if self.tick_token == sig.token and (sig.limit_price is None or self._reaches(p, price)):
            why = self._fill(p, price)
            if why:
                del self.pos[sig.token]
                return why
        return ""

    # ---- fills ---------------------------------------------------------------
    def _slipped(self, p: _Pos, price: float, side: Side) -> float:
        px = round_to_tick(price + side.sign * self.slip * p.inst.tick_size, p.inst.tick_size, side)
        return max(px, p.inst.tick_size)

    @staticmethod
    def _reaches(p: _Pos, price: float) -> bool:
        """Does trading at ``price`` fill the limit entry?"""
        beyond = p.sig.limit_through_ticks * p.inst.tick_size
        return (price - p.sig.limit_price) * p.sign <= -beyond + (1e-9 if beyond else 0.0)

    def _fill(self, p: _Pos, price: float) -> str:
        """Fills ``p`` at ``price``; the reason it can't, or ''."""
        sig = p.sig
        px = round_to_tick(price, p.inst.tick_size) if sig.limit_price is not None else self._slipped(p, price, p.side)
        if sig.max_price is not None and (px - sig.max_price) * p.sign > 1e-9:
            return "order not filled: price beyond max entry price"
        if sig.min_price is not None and (sig.min_price - px) * p.sign > 1e-9:
            return "order not filled: price short of min entry price"
        p.state, p.entry, p.entry_ts, p.high, p.low = "OPEN", px, self.clock.now(), px, px
        if p.tracker is None:
            try:
                p.tracker = StopTracker(sig.stop, px, p.sign, sig.target)
            except InvalidStop:
                self._exit(p, price, "INVALID_RISK_AT_FILL")
                return ""
        p.initial_stop = p.tracker.stop
        return ""

    def _unfilled(self, p: _Pos, why: str = "order not filled") -> None:
        self.pos.pop(p.sig.token, None)
        self.reject(p.sig, why)
        self.on_closed(p, None)

    def _stop_moved(self, p: _Pos, old: float, reason: str) -> None:
        p.stop_history.append((self.clock.now().isoformat(timespec="seconds"), old, p.tracker.stop, reason))

    def _follow(self, p: _Pos, price: float) -> None:
        old = p.tracker.stop
        p.tracker.update(price)
        if p.tracker.stop != old:
            self._stop_moved(p, old, "TRAIL")

    def _exit(self, p: _Pos, price: float, reason: str) -> None:
        now, cfg = self.clock.now(), self.cfg.charges
        px = self._slipped(p, price, p.side.opposite)
        p.high, p.low = max(p.high, px), min(p.low, px)
        gross = (px - p.entry) * p.qty * p.sign
        charges = 0.0 if p.inst.is_index else round_trip_charges(
            p.inst, p.side, p.qty, p.entry, px, cfg, delivery=p.entry_ts.date() != now.date()).total
        reference = p.exit_reference if p.exit_reference is not None else price
        p.exit_reason = reason
        rec = TradeRecord(p.pid, p.sig.strategy, p.inst.key, p.side, p.qty, p.entry, px, p.entry_ts, now,
                          round(gross, 4), round(charges, 4), round(gross - charges, 4), reason,
                          round((p.entry - p.decision) * p.sign, 4),
                          meta={"exit_slippage": round((reference - px) * p.sign, 4), "stop_history": p.stop_history,
                                "initial_stop": p.initial_stop, "final_stop": p.tracker.stop if p.tracker else None,
                                "token": p.inst.token})
        del self.pos[p.sig.token]
        self.on_closed(p, rec)

    # ---- one bar ---------------------------------------------------------------
    def at_open(self, token: int, price: float) -> None:
        p = self.pos.get(token)
        if p is None:
            return
        if p.state == "EXITING":
            return self._exit(p, price, p.exit_reason)
        if p.state == "ENTERING":
            limit = p.sig.limit_price
            if self.clock.now() > p.expires:
                return self._unfilled(p)
            ended = self.gate.expired(self.clock.now())
            if ended:
                return self._unfilled(p, f"{ended}, order cancelled")
            if limit is not None and not self._reaches(p, price):
                return  # waits for the limit
            why = self._fill(p, price)
            if why:
                return self._unfilled(p, why)
        self._check_price(token, price)

    def _check_price(self, token: int, price: float) -> None:
        p = self.pos.get(token)
        if p is None or p.state != "OPEN":
            return
        p.high, p.low = max(p.high, price), min(p.low, price)
        self._follow(p, price)
        hit = p.tracker.check(price)
        if hit:
            self._exit(p, price, hit)

    def in_range(self, bar: Candle, end: datetime) -> None:
        self.bar_end = end
        try:
            p = self.pos.get(bar.token)
            if p is None or p.state == "EXITING" or (p.state == "ENTERING" and p.sig.limit_price is None):
                return  # fills at the next open
            worst, best = (bar.low, bar.high) if p.sign > 0 else (bar.high, bar.low)
            if p.state == "ENTERING":
                if end > p.expires:
                    return self._unfilled(p)
                if not self._reaches(p, worst):
                    return
                self._fill(p, p.sig.limit_price)
                p.limit_bar = bar.start
                if bar.token not in self.pos:
                    return
            fresh = p.limit_bar == bar.start  # the best price may have come before the fill
            stop, target = p.tracker.stop, p.tracker.target
            hit_target = not fresh and target is not None and (best - target) * p.sign >= 0
            if (worst - stop) * p.sign <= 0:
                p.ambiguous = p.ambiguous or hit_target
                return self._exit(p, stop, "STOP")
            if hit_target:  # nothing beyond the target counts: the trade was over
                p.high, p.low = (p.high, min(p.low, bar.low)) if p.sign > 0 else (max(p.high, bar.high), p.low)
                return self._exit(p, target, "TARGET")
            p.high, p.low = (p.high, min(p.low, bar.low)) if fresh and p.sign > 0 else (
                max(p.high, bar.high), p.low) if fresh else (max(p.high, bar.high), min(p.low, bar.low))
            if not fresh:
                self._follow(p, best)
        finally:
            self.bar_end = None

    def at_close(self, token: int, price: float) -> None:
        self._check_price(token, price)

    def close_all(self, reason: str) -> None:
        for token, p in list(self.pos.items()):
            if p.state == "ENTERING":
                self._unfilled(p)
            else:
                self._exit(p, self.store.ltp(token), reason)


class _ReplayEngine(StrategyEngine):
    """An error in the strategy ends the replay instead of being logged and ignored."""

    def _call(self, s: Strategy, fn, *args):
        return fn(*args)

    def on_dropped(self, sig: Signal) -> None:
        self.port.count_signal(sig)
        self.port.reject(sig, "outside the strategy's entry window")


def _first_day(data: dict[int, list[Candle]], native: dict[int, dict[int, list[Candle]]], need: dict[int, int],
               ) -> date | None:
    """Without a start date: the first day on which some stock has enough history."""
    days = []
    for token, bars in data.items():
        history = {tf: native.get(token, {}).get(tf) or resample(bars, tf) for tf in need}
        if all(len(history[tf]) >= n for tf, n in need.items()):
            ready = max((candle_end(history[tf][n - 1]).date() for tf, n in need.items() if n), default=date.min)
            days += [b.start.date() for b in bars if b.start.date() > ready][:1]
    return min(days, default=None)


def run_strategy_replay(klass: type[Strategy], inst: Instance, strategy_id: str, cfg: AppConfig,
                        instruments: dict[str, Instrument], data: dict[str, list[Candle]],
                        native: dict[str, dict[int, list[Candle]]] | None = None, trade_from: date | None = None,
                        db: StrategyDB | None = None, oos_fraction: float = 0.3, data_dir: str = ":memory:",
                        windows: list | None = None, index_points: bool = False,
                        on_progress: Callable[[int, int], None] | None = None,
                        gate: EntryGate = NO_GATE) -> ReplayResult:
    """``data``: symbol -> bars that drive the replay, all of one timeframe. ``native``:
    symbol -> minutes -> ready-made candles; the rest is built from the bars.
    Bars before ``trade_from`` are history the strategy finds in ``on_start``.
    ``gate``: the market sessions entries are allowed in."""
    by_token = {instruments[s].token: bars for s, bars in data.items()}
    for token, bars in by_token.items():
        for b in bars:
            b.token = token
    native_by_token = {instruments[s].token: tfs for s, tfs in (native or {}).items() if s in data}
    for token, tfs in native_by_token.items():
        for cs in tfs.values():
            for c in cs:
                c.token = token
    bar_tfs = {b.timeframe for bars in data.values() for b in bars}
    if len(bar_tfs) != 1:
        raise ValueError(f"replay bars must share one timeframe, got {sorted(bar_tfs)}")
    bar_tf = bar_tfs.pop()
    gate.check_bars(bar_tf)
    tfs = tuple(sorted({tf.minutes for tf in inst.timeframes.values()}))
    unbuilt = sorted(tf for tf in tfs if tf < DAY_MIN and tf % bar_tf and (
        tf == tfs[0] or any(tf not in native_by_token.get(t, {}) for t in by_token)))
    if unbuilt:
        raise ValueError(f"timeframes {unbuilt} (minutes) cannot be built from {bar_tf}-minute bars")
    per_role = klass.history_candles(inst.params)
    need = {tf.minutes: per_role[role] for role, tf in inst.timeframes.items()}
    if trade_from is None:
        trade_from = _first_day(by_token, native_by_token, need)
        if trade_from is None:
            raise ValueError("not enough data: the strategy needs " + ", ".join(
                f"{n} candles of {inst.timeframes[r]}" for r, n in per_role.items() if r in inst.timeframes)
                + " before the first trading day")

    by_time: dict[datetime, list[Candle]] = defaultdict(list)
    for bars in by_token.values():
        for b in bars:
            by_time[b.start].append(b)
    times = sorted(by_time)
    days = sorted({t.date() for t in times if t.date() >= trade_from})
    clock = FakeClock(times[0])
    store = ReplayStore({i.token: i for s, i in instruments.items() if s in data}, tfs, bar_tf,
                        max(cfg.candle_history, *need.values()), native_by_token)
    port = VirtualPort(cfg, store, clock, cfg.paper.slippage_ticks, index_points, gate)
    engine = _ReplayEngine(store, clock, port, port.submit, MemoryAlerter())
    strategy = klass(inst.name, list(by_token), inst.params, windows or None)
    strategy.configure_runtime({
        "run_mode": "replay", "data_dir": data_dir, "charges": cfg.charges,
        "session_open": cfg.session.market_open.strftime("%H:%M"), "square_off": cfg.session.square_off,
        "last_entry": cfg.session.last_entry, "shared": {}, "journal": db, "entry_gate": gate})
    engine.add(strategy)
    timeframes = {role: str(tf) for role, tf in inst.timeframes.items()}
    rows: list[dict] = []

    def closed(p: _Pos, rec: TradeRecord | None) -> None:
        token = p.sig.token
        if rec is not None:
            row = trade_row(
                rec, trade_id=f"{inst.name}-{p.pid}", strategy_id=strategy_id, version=klass.version,
                profile=inst.profile.name, timeframes=timeframes, mode="REPLAY", run_mode="replay",
                token=p.inst.token, symbol=p.inst.tradingsymbol, signal=p.sig, decision_price=p.decision,
                initial_stop=p.initial_stop, high=p.high, low=p.low, ambiguous=p.ambiguous)
            gate.sessions.label(row)
            rows.append(row)
        engine.notify_closed(p.sig.strategy, token, rec.net_pnl if rec else 0.0,
                             rec.exit_reason if rec else "ENTRY_NOT_FILLED", rec)

    port.on_closed = closed

    def session_blocked(sig: Signal, why: str) -> None:
        if db is not None:
            db.record_rejected_signal(
                strategy=inst.name, profile=inst.profile.name, token=sig.token,
                symbol=store.instruments[sig.token].tradingsymbol, ts=clock.now(), signal_ts=sig.ts,
                direction=sig.direction.name, price=store.ltp(sig.token), reason=why)

    port.on_session_blocked = session_blocked

    def tick(bar: Candle, price: float) -> None:
        store.ticks[bar.token] = Tick(bar.token, price, clock.now(), clock.monotonic_ns())

    def to_strategy(bar: Candle) -> None:
        port.tick_token = bar.token
        try:
            engine.on_tick(store.ticks[bar.token])
        finally:
            port.tick_token = None

    def breakout(bar: Candle) -> None:
        up, down = strategy.breakout_levels(engine.context(strategy.name), bar.token)
        reached = [x for x, hit in ((up, up is not None and bar.high >= up), (down, down is not None and bar.low <= down))
                   if hit]
        if not reached or bar.token in port.pos:
            return
        tick(bar, min(reached, key=lambda x: abs(x - bar.open)))
        to_strategy(bar)
        p = port.pos.get(bar.token)
        if p is not None and p.state == "OPEN":  # did the bar's worst price come before or after the entry?
            worst = bar.low if p.sign > 0 else bar.high
            p.ambiguous = (worst - p.tracker.stop) * p.sign <= 0

    def deliver(candles: list[Candle]) -> None:
        for c in sorted(candles, key=lambda c: (c.token, c.timeframe)):
            engine.on_candle(c, clock.monotonic_ns())
        if candles:
            engine.on_batch_end()

    def square_off() -> None:
        port.blocked = "square-off done for today"
        port.close_all("SQUAREOFF: scheduled intraday square-off")

    bar_len = timedelta(minutes=bar_tf)
    same_day = not inst.profile.overnight
    started = False
    last_day: date | None = None
    for t in times:
        bars = sorted(by_time[t], key=lambda b: b.token)
        day = t.date()
        if same_day and last_day is not None and day != last_day and not port.blocked:
            square_off()  # the data stopped early that day
        if day != last_day:
            port.blocked = ""
            if on_progress and started and days:
                on_progress(days.index(day), len(days))
        last_day = day
        clock.set(t)
        done = store.reveal(t)
        for b in bars:
            done += store.open_bar(b)
        if not started and day >= trade_from:
            started = True
            engine.start()
        elif started:
            deliver(done)
        for b in bars:
            tick(b, b.open)
            if started:
                port.at_open(b.token, b.open)
                to_strategy(b)
        if started:
            for b in bars:
                if strategy.tick_based:
                    breakout(b)
                port.in_range(b, t + bar_len)
        clock.set(t + bar_len - timedelta(seconds=1))
        ending = []
        for b in bars:
            ending += store.close_bar(b)
            tick(b, b.close)
            if started:
                port.at_close(b.token, b.close)
                to_strategy(b)
        clock.set(t + bar_len)
        store.end_forming(clock.now())
        done = store.complete(ending) + store.reveal(clock.now())
        if started:
            deliver(done)
            if same_day and not port.blocked and clock.now() + bar_len > datetime.combine(
                    day, cfg.session.square_off, IST):
                square_off()
    port.close_all("END_OF_DATA")
    split = split_samples(rows, days, oos_fraction)
    if db is not None:
        for row in rows:
            db.journal_trade(row)
        db.flush()
    if on_progress and days:
        on_progress(len(days), len(days))
    return ReplayResult(rows, split, days, port.signals, dict(port.rejections.most_common()),
                        by_session={name: {k: c[k] for k in ("signals", "rejected", "session_blocked")}
                                    for name, c in port.by_session.items()})
