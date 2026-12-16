"""Deterministic historical replay for MTF_ADX_PULLBACK_V1.

Uses the SAME strategy code as live trading (rules, filters, exit policies,
state machine), driven by 1-minute OHLCV bars instead of ticks:

- Strictly chronological. A 2/5/15-minute candle becomes visible only after
  its last 1-minute bar has been processed (no look-ahead, no future leakage).
- Intrabar order is unknown and never invented: see ``VariantRunner.on_bar``
  for the conservative rules (ambiguous bars are discarded or assume the stop).
- Indicators are warmed up on the first days; no trades until ready.
- Every variant (V0 + shadow variants) runs as a hypothetical book with the
  configured slippage and the real Zerodha charge schedule.
- Trading dates are split chronologically into in-sample / out-of-sample.
  No parameter is optimized.

Input: a directory of CSV files ``<SYMBOL>.csv`` with columns
``date,open,high,low,close,volume`` (1-minute, IST timestamps), or Kite history.
"""

from __future__ import annotations

import csv
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .clock import IST, to_ist
from .config import ChargesConfig
from .indicators import IndicatorSeries, Snapshot
from .marketdata.candles import bucket_start
from .models import Candle, Instrument, InstrumentType, Tick
from .strategies.mtf_adx.conditions import BuyRules
from .strategies.mtf_adx.core import VariantRunner
from .strategies.mtf_adx.executors import VirtualBook
from .strategies.mtf_adx.params import REAL_VARIANT, StrategyParams, VariantConfig, parse_variants
from .strategies.mtf_adx.persistence import StrategyDB

log = logging.getLogger("algotrade.replay")

SESSION_OPEN, SESSION_CLOSE = time(9, 15), time(15, 30)


def load_csv(path: Path, token: int) -> list[Candle]:
    out = []
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            ts = to_ist(datetime.fromisoformat(row["date"]))
            out.append(Candle(token, 1, ts, float(row["open"]), float(row["high"]), float(row["low"]),
                              float(row["close"]), int(float(row.get("volume") or 0)), True))
    return sorted(out, key=lambda c: c.start)


class _Agg:
    """Builds completed higher-timeframe candles from 1-minute bars."""

    def __init__(self, token: int, tf: int):
        self.token, self.tf = token, tf
        self.cur: Candle | None = None

    def open_bucket(self, bar: Candle) -> list[Candle]:
        """Called BEFORE the bar is evaluated: closes a bucket that ended without
        its last minute (a gap) and opens the bucket ``bar`` belongs to, so the
        forming candle's open is known. Returns candles completed by the gap."""
        b = bucket_start(bar.start, self.tf, SESSION_OPEN, SESSION_CLOSE)
        out = []
        if self.cur is not None and self.cur.start != b:
            self.cur.complete = True
            out.append(self.cur)
            self.cur = None
        if self.cur is None and b is not None:
            self.cur = Candle(self.token, self.tf, b, bar.open, bar.high, bar.low, bar.close, 0, False, 0)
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
        close = datetime.combine(c.start.date(), SESSION_CLOSE, IST)
        if bar.start + timedelta(minutes=1) >= min(c.start + timedelta(minutes=self.tf), close):
            c.complete = True
            self.cur = None
            return [c]
        return []


class ReplayView:
    session_open = "09:15"

    def __init__(self, instruments: dict[int, Instrument], charges: ChargesConfig, p: StrategyParams):
        self.instruments = instruments
        self.charges = charges
        self.p = p
        self.series: dict[int, dict[int, IndicatorSeries]] = {}
        self.aggs: dict[int, dict[int, _Agg]] = {}
        self._now = datetime(2000, 1, 1, tzinfo=IST)
        for t in instruments:
            ip = p.indicators
            self.series[t] = {tf: IndicatorSeries(tf, ip.dmi_period, ip.sma_fast, ip.sma_slow, ip.volume_period,
                                                  history=max(400, ip.sma_slow + 50)) for tf in (2, 5, 15)}
            self.aggs[t] = {tf: _Agg(t, tf) for tf in (2, 5, 15)}

    def s(self, token: int, tf: int, k: int | None = None) -> list[Snapshot]:
        ser = self.series[token][tf]
        return list(ser.snapshots) if k is None else ser.last(k)

    def forming2(self, token: int) -> Candle | None:
        return self.aggs[token][2].cur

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
        need = {2: ip.min_candles_2m, 5: ip.min_candles_5m, 15: ip.min_candles_15m}
        return all(ser[tf].count >= n and ser[tf].latest.adx is not None for tf, n in need.items()) \
            and ser[2].latest.sma200 is not None


@dataclass
class ReplayResult:
    trades: list[dict]
    in_sample_end: date | None
    days: list[date]


def run_replay(data: dict[str, list[Candle]], p: StrategyParams, variants: list[VariantConfig] | None = None,
               charges: ChargesConfig | None = None, db: StrategyDB | None = None, oos_fraction: float = 0.3,
               square_off: time = time(15, 10)) -> ReplayResult:
    """``data``: symbol -> 1-minute candles (all instruments NSE equity)."""
    charges = charges or ChargesConfig()
    variants = [VariantConfig(**{**REAL_VARIANT.__dict__, "description": "Baseline (replay)"})] + [
        v for v in (variants if variants is not None else parse_variants(None)) if v.id != "V0"]
    instruments = {}
    for i, sym in enumerate(sorted(data)):
        tok = 900000 + i
        instruments[tok] = Instrument(tok, sym, "NSE", InstrumentType.EQ, 1, 0.05)
        for c in data[sym]:
            c.token = tok
    view = ReplayView(instruments, charges, p)
    rules = BuyRules(p)
    runners = []
    for v in variants:
        book = VirtualBook(charges, p.virtual_slippage_ticks, on_closed=lambda t, i: None)
        runners.append(VariantRunner(v, p, book, db, "replay", real=False))

    by_minute: dict[datetime, list[Candle]] = defaultdict(list)
    for sym, bars in data.items():
        for b in bars:
            by_minute[b.start].append(b)
    prev_close: dict[int, float] = {}
    days = sorted({t.date() for t in by_minute})
    flattened: set[date] = set()
    for t in sorted(by_minute):
        bars = sorted(by_minute[t], key=lambda b: b.token)
        # 1) buckets closed by a gap (no bar for their last minute) complete now
        view._now = t
        closed2: set[int] = set()
        for b in bars:
            for tf in (2, 5, 15):
                for done in view.aggs[b.token][tf].open_bucket(b):
                    view.series[b.token][tf].update(done)
                    closed2.add(b.token) if tf == 2 else None
        _close_2m(closed2, view, rules, runners)
        # 2) intrabar evaluation: only data up to this bar's start is known
        for b in bars:
            if view.ready(b.token):
                for r in runners:
                    r.on_bar(b.token, b, prev_close.get(b.token, b.open), view)
        # 3) the bar completes; candles ending with it become visible
        view._now = t + timedelta(minutes=1)
        closed2 = set()
        for b in bars:
            for tf in (2, 5, 15):
                for done in view.aggs[b.token][tf].add(b):
                    view.series[b.token][tf].update(done)
                    if tf == 2:
                        closed2.add(b.token)
            prev_close[b.token] = b.close
        _close_2m(closed2, view, rules, runners)
        if view._now.time() >= square_off and view._now.date() not in flattened:
            flattened.add(view._now.date())
            for r in runners:
                for st in list(r.stocks.values()):
                    if st.phase == "IN_TRADE" and st.trade and not st.trade.exit_decision:
                        st.trade.exit_decision = "SQUARE_OFF"
                        r.exec.exit(st.token, "SQUARE_OFF", prev_close.get(st.token, st.trade.entry_price),
                                    now=view._now)
                    elif st.phase == "SETUP":
                        r._end_setup(st, "EXPIRED", "SESSION_END")
                    elif st.phase == "ENTRY_PENDING":
                        r.exec.cancel_entry(st.token)
    trades = [row for r in runners for row in r.closed]
    split = days[int(len(days) * (1 - oos_fraction))] if days and 0 < oos_fraction < 1 else None
    for row in trades:
        row["sample"] = "OUT_OF_SAMPLE" if split and row["trading_date"] >= split.isoformat() else "IN_SAMPLE"
        row["details"]["sample"] = row["sample"]
    if db is not None:
        db.flush()
    return ReplayResult(trades, split, days)


def _close_2m(tokens: set[int], view: ReplayView, rules: BuyRules, runners: list[VariantRunner]) -> None:
    for tok in sorted(tokens):
        if not view.ready(tok):
            continue
        ser = view.series[tok]
        ev = rules.mandatory(ser[2].last(2), ser[5].last(2), ser[15].last(2))
        for r in runners:
            r.on_2m_close(tok, ev, view)


def fetch_kite_minutes(kite, instruments: dict[str, Instrument], start: datetime, end: datetime) -> dict[str, list[Candle]]:
    """1-minute history from Kite in 60-day chunks (Kite's limit for minute data)."""
    import time as _t
    out: dict[str, list[Candle]] = {}
    for sym, inst in instruments.items():
        bars: list[Candle] = []
        cur = start
        while cur < end:
            nxt = min(end, cur + timedelta(days=59))
            for r in kite.historical_data(inst.token, cur, nxt, "minute"):
                bars.append(Candle(inst.token, 1, to_ist(r["date"]), float(r["open"]), float(r["high"]),
                                   float(r["low"]), float(r["close"]), int(r.get("volume") or 0), True))
            cur = nxt
            _t.sleep(0.35)  # 3 requests/second limit
        out[sym] = sorted({b.start: b for b in bars}.values(), key=lambda b: b.start)
    return out
