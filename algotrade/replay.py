"""Deterministic historical replay for MTF_ADX_PULLBACK_V1, plus history loading
shared with the replay of other strategies (``strategy_replay.py``).

Uses the SAME strategy code as live trading (rules, filters, exit policies,
state machine), driven by OHLCV bars instead of ticks:

- Strictly chronological. A candle of any timeframe becomes visible only once
  it has completed (no look-ahead, no future leakage).
- With Kite history every timeframe of the profile is fetched at its own
  interval, so a 15m or 1d role is not limited by 1-minute data. The bars that
  drive entries and exits are the execution timeframe's own candles, with two
  exceptions: 1-minute bars for 2m execution (same 60-day request limit, finer
  price path) and 15-minute bars for daily or longer execution, because entries
  are only allowed at certain times of the day.
- Intrabar order is unknown and never invented: see ``VariantRunner.on_bar``
  for the conservative rules (ambiguous bars are discarded or assume the stop).
- Indicators are warmed up on history before the first replay date (Kite), or
  on the first days of the files (CSV); no trades until ready.
- Profiles with mandatory square-off (scalping, intraday) are flat every day.
  Overnight profiles (swing, long-term) keep positions until their own exit,
  and pay delivery charges on them. An exit decided on a candle that closes with
  the session fills at the next open. Trades still open when the data ends are
  closed at the last price as END_OF_DATA.
- Every variant (V0 + shadow variants) runs as a hypothetical book with the
  configured slippage and the real Zerodha charge schedule.
- Trading dates are split chronologically into in-sample / out-of-sample.
  No parameter is optimized.

Input: a directory of CSV files ``<SYMBOL>.csv`` with columns
``date,open,high,low,close,volume`` (1-minute, IST timestamps), or Kite history.
"""

from __future__ import annotations

import csv
import json
import logging
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable

from .clock import IST, to_ist
from .config import ChargesConfig
from .indicators import IndicatorSeries, Snapshot
from .market_sessions import NO_GATE, EntryGate, MarketSessions
from .marketdata.candles import SESSION_CLOSE, SESSION_OPEN, bucket_end, bucket_start, candle_end
from .marketdata.kite_feed import HISTORY_TIMEFRAMES, HistoricalLoader, history_days
from .models import Candle, Instrument, InstrumentType, Tick
from .strategies.mtf_adx.conditions import BuyRules, Evaluation
from .strategies.mtf_adx.core import VariantRunner
from .strategies.mtf_adx.executors import VirtualBook
from .strategies.mtf_adx.params import REAL_VARIANT, StrategyParams, VariantConfig, parse_variants
from .journal import StrategyDB
from .timeframes import DAY_MIN, DEFAULT_PROFILES, parse_profile, TradingProfile

log = logging.getLogger("algotrade.replay")

DAILY_EXECUTION_BARS = 15  # minutes: the bars that drive daily or longer execution


def load_csv(path: Path, token: int) -> list[Candle]:
    by_timestamp: dict[datetime, Candle] = {}
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            ts = to_ist(datetime.fromisoformat(row["date"]))
            by_timestamp[ts] = Candle(token, 1, ts, float(row["open"]), float(row["high"]), float(row["low"]),
                                      float(row["close"]), int(float(row.get("volume") or 0)), True)
    return [by_timestamp[t] for t in sorted(by_timestamp)]


class _Agg:
    """Builds completed higher-timeframe candles from 1-minute bars."""

    def __init__(self, token: int, tf: int):
        self.token, self.tf = token, tf
        self.cur: Candle | None = None

    def open_bucket(self, bar: Candle) -> list[Candle]:
        """Called BEFORE the bar is evaluated: closes a bucket that ended without
        its last bar (a gap) and opens the bucket ``bar`` belongs to, so the
        forming candle's open is known. Returns candles completed by the gap."""
        b = bucket_start(bar.start, self.tf, SESSION_OPEN, SESSION_CLOSE)
        out = []
        if self.cur is not None and self.cur.start != b:
            self.cur.complete = True
            out.append(self.cur)
            self.cur = None
        if self.cur is None and b is not None:
            # only the open is known before the bar is evaluated
            self.cur = Candle(self.token, self.tf, b, bar.open, bar.open, bar.open, bar.open, 0, False, 0)
        return out

    def add(self, bar: Candle) -> list[Candle]:
        """Called AFTER the bar: folds it in; returns the candle if the bucket is done."""
        c = self.cur
        if c is None:
            return []
        if c.ticks:
            c.high, c.low = max(c.high, bar.high), min(c.low, bar.low)
        else:
            c.high, c.low = bar.high, bar.low
        c.close = bar.close
        c.volume += bar.volume
        c.ticks += 1
        if bar.start + timedelta(minutes=bar.timeframe) >= bucket_end(c.start, self.tf):
            c.complete = True
            self.cur = None
            return [c]
        return []


class ReplayView:
    session_open = "09:15"

    def __init__(self, instruments: dict[int, Instrument], charges: ChargesConfig, p: StrategyParams,
                 profile: TradingProfile | None = None, native: dict[int, dict[int, list[Candle]]] | None = None):
        self.instruments = instruments
        self.charges = charges
        self.p = p
        self.profile = profile or DEFAULT_PROFILES["scalping"]
        self.role_tf = {
            2: self.profile.execution.minutes,
            5: self.profile.pullback.minutes,
            15: self.profile.trend.minutes,
        }
        self.execution_tf = self.role_tf[2]
        self.timeframes = sorted(set(self.role_tf.values()))
        # Higher-timeframe history supplied ready-made; the rest is built from the bars.
        # Daily or longer execution candles are both: ready-made, and built for the forming one.
        self.native = {t: {tf: deque(cs) for tf, cs in (native or {}).get(t, {}).items()
                           if tf in self.timeframes and (tf != self.execution_tf or tf >= DAY_MIN)}
                       for t in instruments}
        self.series: dict[int, dict[int, IndicatorSeries]] = {}
        self.aggs: dict[int, dict[int, _Agg]] = {}
        self._now = datetime(2000, 1, 1, tzinfo=IST)
        for t in instruments:
            ip = p.indicators
            self.series[t] = {tf: IndicatorSeries(tf, ip.dmi_period, ip.sma_fast, ip.sma_slow, ip.volume_period,
                                                  history=max(400, ip.sma_slow + 50)) for tf in self.timeframes}
            self.aggs[t] = {tf: _Agg(t, tf) for tf in self.timeframes
                            if tf not in self.native[t] or tf == self.execution_tf}

    def advance(self, now: datetime) -> None:
        """Move the clock and reveal the ready-made candles that are final by ``now``."""
        self._now = now
        for tok, by_tf in self.native.items():
            for tf, pending in by_tf.items():
                while pending and candle_end(pending[0]) <= now:
                    self.series[tok][tf].update(pending.popleft())

    def s(self, token: int, tf: int, k: int | None = None) -> list[Snapshot]:
        actual = self.role_tf[tf]
        ser = self.series[token][actual]
        return list(ser.snapshots) if k is None else ser.last(k)

    def forming2(self, token: int) -> Candle | None:
        return self.aggs[token][self.execution_tf].cur

    def instrument(self, token: int) -> Instrument:
        return self.instruments[token]

    def now(self) -> datetime:
        return self._now

    def fresh(self, token: int) -> tuple[bool, str]:
        return True, ""

    def last_tick(self, token: int) -> Tick | None:
        return None

    def ready(self, token: int) -> bool:
        ip = self.p.indicators
        ser = self.series[token]
        need = {
            self.role_tf[2]: ip.min_candles_2m,
            self.role_tf[5]: ip.min_candles_5m,
            self.role_tf[15]: ip.min_candles_15m,
        }
        if not all(ser[tf].count >= n and ser[tf].latest is not None and ser[tf].latest.adx is not None
                   for tf, n in need.items()):
            return False
        execution = ser[self.execution_tf].latest
        return execution is not None and execution.sma200 is not None


@dataclass
class ReplayResult:
    trades: list[dict]
    in_sample_end: date | None
    days: list[date]
    signals: int = 0  # entry signals given (MTF_ADX_PULLBACK: candles that passed all trend rules, for V0)
    rejections: dict[str, int] = field(default_factory=dict)  # why some did not become trades
    candles_checked: int | None = None  # MTF_ADX_PULLBACK only: red candles in the entry window
    rule_passes: dict[str, int] = field(default_factory=dict)  # ... and how many of them passed each rule
    # market session of the signal -> {"signals", "rejected", "session_blocked"}; V0 only
    by_session: dict[str, dict[str, int]] = field(default_factory=dict)


NOT_TRADED = {  # V0's setup outcomes in plain words; a code that isn't here is shown as it is
    "SMA_PROXIMITY": "too far from SMA 20",
    "SETUP_LOW_BREACHED": "price reached the setup candle's low before the entry",
    "AMBIGUOUS_BAR": "one bar touched both the entry and the setup low, so the order is unknown",
    "NEXT_CANDLE_CLOSED_WITHOUT_ENTRY": "the next candle did not reach the entry",
    "VALID_CANDLES_PASSED": "no candle reached the entry in time",
    "SESSION_END": "the day ended first",
    "ENTRY_WINDOW_ENDED": "entry hours had ended",
    "ENTRY_TOO_EXTENDED": "price had already moved too far past the entry",
    "TREND_CONDITIONS_INVALID": "the trend rules no longer held at the entry",
    "INVALID_RISK": "the entry was not above the stop",
    "SESSION_NOT_ALLOWED": "the market session was not allowed",
}


def _count_candle(tok: int, ev: Evaluation, view: ReplayView, runner: VariantRunner, funnel: Counter,
                  passes: Counter) -> None:
    """Counts what ``VariantRunner._maybe_new_setup`` looks at: setup candles in the entry window."""
    p = runner.p
    if not runner.rules.is_setup_candle(view.s(tok, 2, 1)[-1]):
        return
    if not runner.daily and not (p.first_entry <= view.now().time() < p.last_entry):
        return
    funnel["checked"] += 1
    funnel["passed"] += ev.ok
    role = {"2m": str(view.profile.execution), "5m": str(view.profile.pullback), "15m": str(view.profile.trend)}
    for name, ok in ev.conditions.items():
        prefix, _, rest = name.partition("_")
        passes[f"{role.get(prefix, prefix)} {rest.replace('_', ' ')}"] += ok


def _not_traded(db: StrategyDB, passed: int) -> dict[str, int]:
    """Why V0's setups did not become trades, most common first."""
    out: Counter = Counter()
    rows = db.query("SELECT outcome, reasons FROM setups WHERE run_mode='replay' AND variant='V0'")
    for r in rows:
        if r["outcome"] != "ENTERED":
            codes = [c.split(":")[0] for c in json.loads(r["reasons"])]
            out[NOT_TRADED.get(codes[0], codes[0]) if codes else r["outcome"]] += 1
    if passed > len(rows):
        out["another setup or trade was already open"] = passed - len(rows)
    return dict(out.most_common())


def _signals_by_session(db: StrategyDB, passed: Counter, sessions: MarketSessions,
                        execution: timedelta) -> dict[str, dict[str, int]]:
    """A signal here is a setup candle that passed all trend rules; it counts in the session it
    closed in. Those that did not become a trade are rejected."""
    out = {name: {"signals": n, "rejected": n, "session_blocked": 0} for name, n in passed.items()}
    for r in db.query("SELECT outcome, reasons, setup_start FROM setups WHERE run_mode='replay' AND variant='V0'"):
        row = out.setdefault(sessions.name_at(datetime.fromisoformat(r["setup_start"]) + execution),
                             {"signals": 0, "rejected": 0, "session_blocked": 0})
        row["rejected"] -= r["outcome"] == "ENTERED"
        row["session_blocked"] += "SESSION_NOT_ALLOWED" in r["reasons"]
    return out


def split_samples(rows: list[dict], days: list[date], oos_fraction: float) -> date | None:
    """Marks every trade as in or out of sample. Returns the first out-of-sample day. Only the
    row may change: the journal may still be writing its ``details``."""
    split = days[int(len(days) * (1 - oos_fraction))] if days and 0 < oos_fraction < 1 else None
    for row in rows:
        row["sample"] = "OUT_OF_SAMPLE" if split and row["trading_date"] >= split.isoformat() else "IN_SAMPLE"
    return split


def run_replay(data: dict[str, list[Candle]], p: StrategyParams, variants: list[VariantConfig] | None = None,
               charges: ChargesConfig | None = None, db: StrategyDB | None = None, oos_fraction: float = 0.3,
               square_off: time = time(15, 10), profile: TradingProfile | str = "scalping",
               native: dict[str, dict[int, list[Candle]]] | None = None, trade_from: date | None = None,
               on_progress: Callable[[int, int], None] | None = None, gate: EntryGate = NO_GATE) -> ReplayResult:
    """``data``: symbol -> bars that drive the replay, all of one timeframe no longer
    than the execution timeframe (all instruments NSE equity).
    ``native``: symbol -> timeframe -> completed higher-timeframe candles. Missing
    ones are built from the bars.
    ``trade_from``: earlier bars only warm up the indicators.
    ``on_progress(done, total)`` is called after each replayed day.
    ``gate``: the market sessions entries are allowed in."""
    charges = charges or ChargesConfig()
    variants = [VariantConfig(**{**REAL_VARIANT.__dict__, "description": "Baseline (replay)"})] + [
        v for v in (variants if variants is not None else parse_variants(None)) if v.id != "V0"]
    instruments = {}
    for i, sym in enumerate(sorted(data)):
        tok = 900000 + i
        instruments[tok] = Instrument(tok, sym, "NSE", InstrumentType.EQ, 1, 0.05)
        for c in data[sym]:
            c.token = tok
    if isinstance(profile, str):
        profile = parse_profile(profile)
    by_symbol = {inst.tradingsymbol: tok for tok, inst in instruments.items()}
    view = ReplayView(instruments, charges, p, profile,
                      {by_symbol[sym]: tfs for sym, tfs in (native or {}).items() if sym in by_symbol})
    bar_tfs = {b.timeframe for bars in data.values() for b in bars} or {1}
    if len(bar_tfs) > 1:
        raise ValueError(f"replay bars must share one timeframe, got {sorted(bar_tfs)}")
    bar_tf = bar_tfs.pop()
    gate.check_bars(bar_tf)
    built = {tf for aggs in view.aggs.values() for tf in aggs}
    bad = sorted(tf for tf in built if tf < DAY_MIN and tf % bar_tf)
    if bad:
        raise ValueError(f"timeframes {bad} (minutes) cannot be built from {bar_tf}-minute bars")
    rules = BuyRules(p)
    runners = []
    for v in variants:
        book = VirtualBook(charges, p.virtual_slippage_ticks, on_closed=lambda t, i: None, gate=gate)
        role_timeframes = {role: str(tf) for role, tf in profile.roles.items()}
        runners.append(VariantRunner(v, p, book, db, "replay", real=False,
                                     profile=profile.name, timeframes=role_timeframes,
                                     overnight=profile.overnight))

    by_minute: dict[datetime, list[Candle]] = defaultdict(list)
    for sym, bars in data.items():
        for b in bars:
            by_minute[b.start].append(b)
    prev_close: dict[int, float] = {}
    bar_len = timedelta(minutes=bar_tf)
    days = sorted({t.date() for t in by_minute if trade_from is None or t.date() >= trade_from})
    done_days = 0
    flattened: set[date] = set()
    last_day: date | None = None
    same_day = not profile.overnight
    funnel: Counter = Counter()
    passes: Counter = Counter()
    passed_in: Counter = Counter()  # market session -> signals

    def count(tok: int, ev: Evaluation) -> None:
        before = funnel["passed"]
        _count_candle(tok, ev, view, runners[0], funnel, passes)
        passed_in[gate.sessions.name_at(view.now())] += funnel["passed"] - before

    for t in sorted(by_minute):
        bars = sorted(by_minute[t], key=lambda b: b.token)
        day = t.date()
        if on_progress and days and day > days[done_days]:
            done_days += 1
            on_progress(done_days, len(days))
        trading = (trade_from is None or day >= trade_from) and day not in flattened
        if same_day and last_day is not None and day != last_day and last_day not in flattened:
            _close_all(runners, prev_close, view.now(), "SQUARE_OFF")  # bars stopped early that day
        last_day = day
        # 1) buckets closed by a gap (no bar for their last minute) complete now
        view.advance(t)
        closed: set[int] = set()
        for b in bars:
            for tf, agg in view.aggs[b.token].items():
                for done in agg.open_bucket(b):
                    view.series[b.token][tf].update(done)
                    if tf == view.execution_tf:
                        closed.add(b.token)
        if trading:
            _close_execution(closed, view, rules, runners, count)
            # 2) intrabar evaluation: only data up to this bar's start is known
            for b in bars:
                if view.ready(b.token):
                    for r in runners:
                        r.on_bar(b.token, b, prev_close.get(b.token, b.open), view)
        # 3) the bar completes; candles ending with it become visible
        view.advance(t + bar_len)
        closed = set()
        for b in bars:
            for tf, agg in view.aggs[b.token].items():
                for done in agg.add(b):
                    view.series[b.token][tf].update(done)
                    if tf == view.execution_tf:
                        closed.add(b.token)
            prev_close[b.token] = b.close
        if not trading:
            continue
        _close_execution(closed, view, rules, runners, count)
        # Flatten at the last bar boundary that is not after the square-off time.
        if same_day and view.now() + bar_len > datetime.combine(day, square_off, IST):
            flattened.add(day)
            _close_all(runners, prev_close, view.now(), "SQUARE_OFF")
    _close_all(runners, prev_close, view.now(), "END_OF_DATA")
    trades = [row for r in runners for row in r.closed]
    for row in trades:
        gate.sessions.label(row)
    split = split_samples(trades, days, oos_fraction)
    rejections, by_session = {}, {}
    if db is not None:
        db.flush()
        rejections = _not_traded(db, funnel["passed"])
        by_session = _signals_by_session(db, passed_in, gate.sessions, profile.execution.timedelta)
    if on_progress and days:
        on_progress(len(days), len(days))
    return ReplayResult(trades, split, days, funnel["passed"], rejections, funnel["checked"], dict(passes),
                        by_session)


def _close_all(runners: list[VariantRunner], prev_close: dict[int, float], now: datetime, reason: str) -> None:
    for r in runners:
        for st in list(r.stocks.values()):
            if st.phase == "IN_TRADE" and st.trade and (not st.trade.exit_decision or st.trade.exit_waiting):
                st.trade.exit_decision = reason
                r.exec.exit(st.token, reason, prev_close.get(st.token, st.trade.entry_price), now=now)
            elif st.phase == "SETUP":
                r._end_setup(st, "EXPIRED", "SESSION_END")
            elif st.phase == "ENTRY_PENDING":
                r.exec.cancel_entry(st.token)


def _close_execution(tokens: set[int], view: ReplayView, rules: BuyRules, runners: list[VariantRunner],
                     count: Callable[[int, Evaluation], None]) -> None:
    for tok in sorted(tokens):
        if not view.ready(tok):
            continue
        ev = rules.mandatory(view.s(tok, 2, 2), view.s(tok, 5, 2), view.s(tok, 15, 2))
        count(tok, ev)
        for r in runners:
            r.on_2m_close(tok, ev, view)


def data_quality(data: dict[str, list[Candle]], first: date | None = None) -> dict[str, dict]:
    """How complete the bars that drove a replay are, per stock. A day with no bars for
    any stock is a holiday; a short day, such as an early close, shows up as missing bars."""
    days = sorted({b.start.date() for bars in data.values() for b in bars if first is None or b.start.date() >= first})
    out = {}
    for sym, bars in data.items():
        per_day = Counter(b.start.date() for b in bars if first is None or b.start.date() >= first)
        full = -(-375 // bars[0].timeframe) if bars else 0
        short = {d.isoformat(): full - per_day[d] for d in days if per_day[d] < full}
        out[sym] = {"bar_minutes": bars[0].timeframe if bars else None, "days": len(days),
                    "first_day": days[0].isoformat() if days else None, "last_day": days[-1].isoformat() if days else None,
                    "bars": sum(per_day.values()), "expected_bars": full * len(days), "days_with_missing_bars": short}
    return out


def check_replayable(profile: TradingProfile) -> None:
    """Every role needs Kite history."""
    for role, tf in profile.roles.items():
        if tf.minutes not in HISTORY_TIMEFRAMES:
            raise ValueError(f"profile {profile.name}: Kite has no {tf} history for {role}")


def fetch_kite_history(kite, instruments: dict[str, Instrument], first: date, last: date,
                       profile: TradingProfile | str, p: StrategyParams, now: datetime,
                       on_progress: Callable[[int, int], None] | None = None, min_interval_s: float = 0.35,
                       ) -> tuple[dict[str, list[Candle]], dict[str, dict[int, list[Candle]]]]:
    """``fetch_history`` for MTF_ADX_PULLBACK on ``profile``."""
    if isinstance(profile, str):
        profile = parse_profile(profile)
    check_replayable(profile)
    ip = p.indicators
    need = {profile.execution.minutes: max(ip.min_candles_2m, ip.sma_slow),
            profile.pullback.minutes: ip.min_candles_5m, profile.trend.minutes: ip.min_candles_15m}
    return fetch_history(kite, instruments, first, last, need, now, on_progress, min_interval_s)


def fetch_history(kite, instruments: dict[str, Instrument], first: date, last: date, need: dict[int, int],
                  now: datetime, on_progress: Callable[[int, int], None] | None = None, min_interval_s: float = 0.35,
                  longest_bar: int | None = None) -> tuple[dict[str, list[Candle]], dict[str, dict[int, list[Candle]]]]:
    """History for replaying ``first`` to ``last`` (both included): the bars that
    drive the replay, and each higher timeframe at its own Kite interval (with daily
    or longer execution, the execution timeframe too). ``need``: timeframe in minutes
    -> completed candles that must exist on ``first``. The shortest is the execution one.
    ``longest_bar``: drive the replay with bars of at most this many minutes."""
    execution = min(need)
    exec_candles = need[execution]
    higher = {tf: n for tf, n in need.items() if tf != execution}
    bar_tf, bar_warmup = (1 if execution == 2 else execution), (execution, exec_candles)
    if execution >= DAY_MIN:
        higher[execution] = exec_candles
        bar_tf, bar_warmup = DAILY_EXECUTION_BARS, (execution, 1)  # only to have the forming candle complete
    if longest_bar:
        bar_tf = min(bar_tf, longest_bar)
    start = datetime.combine(first, time(0), IST)
    end = min(now, datetime.combine(last + timedelta(days=1), time(0), IST))
    loader = HistoricalLoader(kite, min_interval_s)

    def load(inst: Instrument, tf: int, warm_tf: int, candles: int) -> list[Candle]:
        return loader.load_range(inst, tf, start - timedelta(days=history_days(warm_tf, candles)), end, now)

    bars: dict[str, list[Candle]] = {}
    native: dict[str, dict[int, list[Candle]]] = {}
    for i, (sym, inst) in enumerate(instruments.items(), 1):
        bars[sym] = load(inst, bar_tf, *bar_warmup)
        native[sym] = {tf: load(inst, tf, tf, n) for tf, n in higher.items()}
        if on_progress:
            on_progress(i, len(instruments))
    return bars, native
