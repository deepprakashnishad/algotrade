"""Hand-built indicator snapshots and a fake market view for MTF_ADX_PULLBACK
state-machine tests. Every number is chosen so each mandatory condition can be
flipped independently."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from algotrade.config import ChargesConfig
from algotrade.indicators import Snapshot
from algotrade.models import Candle, Instrument, InstrumentType, Tick
from algotrade.strategies.mtf_adx.core import VariantRunner
from algotrade.strategies.mtf_adx.executors import VirtualBook
from algotrade.strategies.mtf_adx.params import VariantConfig, parse_params

from .conftest import ist

TOK = 111
TOK2 = 222
INST = Instrument(TOK, "AAA", "NSE", InstrumentType.EQ, 1, 0.05)
INST2 = Instrument(TOK2, "BBB", "NSE", InstrumentType.EQ, 1, 0.05)

SETUP_START = ist(9, 59)  # setup candle 09:59-10:01, trigger 10:01-10:03 (2m buckets align to 09:15)


def snap(start, tf, o, h, l, c, volume=1000, **kw) -> Snapshot:
    return Snapshot(start, tf, o, h, l, c, volume, **kw)


def good_2m(start=SETUP_START):
    """[previous, setup] 2m snapshots satisfying every 2m mandatory condition.
    Setup candle is bearish: open 101.0, high 101.2, low 100.1, close 100.3."""
    prev = snap(start - timedelta(minutes=2), 2, 100.6, 101.3, 100.5, 101.0, sma20=100.0, sma200=95.0, adx=24.0,
                plus_di=25.0, minus_di=15.0, atr=0.8, vwap=99.5, vol_sma20=1000.0)
    setup = snap(start, 2, 101.0, 101.2, 100.1, 100.3, sma20=100.2, sma200=95.1, adx=25.0, plus_di=26.0,
                 minus_di=14.0, atr=0.8, vwap=99.6, vol_sma20=1000.0)
    return [prev, setup]


def good_5m():
    return [snap(ist(9, 50), 5, 1, 1, 1, 1, adx=22.0, plus_di=20.0, minus_di=15.0),
            snap(ist(9, 55), 5, 1, 1, 1, 1, adx=23.0, plus_di=21.0, minus_di=14.0)]


def good_15m(adx=25.0, adx_prev=24.0):
    return [snap(ist(9, 30), 15, 1, 1, 1, 1, adx=adx_prev, plus_di=26.0, minus_di=13.0),
            snap(ist(9, 45), 15, 1, 1, 1, 1, adx=adx, plus_di=27.0, minus_di=12.0)]


class FakeView:
    session_open = "09:15"

    def __init__(self):
        self.charges = ChargesConfig()
        self.series = {TOK: {2: good_2m(), 5: good_5m(), 15: good_15m()},
                       TOK2: {2: good_2m(), 5: good_5m(), 15: good_15m()}}
        self.forming = {}
        self.ticks = {}
        self._now = SETUP_START + timedelta(minutes=2)
        self.is_fresh = True
        self.insts = {TOK: INST, TOK2: INST2}

    def s(self, token, tf, k=None):
        xs = self.series[token][tf]
        return list(xs) if k is None else list(xs[-k:])

    def forming2(self, token):
        return self.forming.get(token)

    def instrument(self, token):
        return self.insts[token]

    def now(self):
        return self._now

    def fresh(self, token):
        return (True, "") if self.is_fresh else (False, "stale")

    def last_tick(self, token):
        return self.ticks.get(token)

    # helpers
    def set_now(self, when: datetime):
        self._now = when

    def mutate_last(self, token, tf, **kw):
        xs = self.series[token][tf]
        xs[-1] = replace(xs[-1], **kw)

    def append_2m(self, token, o, h, l, c, **kw):
        last = self.series[token][2][-1]
        start = last.start + timedelta(minutes=2)
        vals = dict(sma20=last.sma20 + 0.05, sma200=last.sma200 + 0.01, adx=last.adx + 0.5,
                    plus_di=last.plus_di + 0.5, minus_di=last.minus_di - 0.5, atr=last.atr, vwap=last.vwap,
                    vol_sma20=last.vol_sma20)
        vals.update(kw)
        self.series[token][2].append(snap(start, 2, o, h, l, c, **vals))
        self._now = start + timedelta(minutes=2)
        return self.series[token][2][-1]


def tick(view: FakeView, token, price, at: datetime | None = None, bid=None, ask=None) -> Tick:
    if at is not None:
        view.set_now(at)
    t = Tick(token, price, view.now(), 0, None, bid if bid is not None else price - 0.05,
             ask if ask is not None else price + 0.05, 5000, 5000)
    view.ticks[token] = t
    return t


def forming(view: FakeView, token, open_, start=None) -> Candle:
    start = start or SETUP_START + timedelta(minutes=2)
    c = Candle(token, 2, start, open_, open_, open_, open_, 500)
    view.forming[token] = c
    return c


def shadow_runner(variant: VariantConfig | None = None, **params) -> VariantRunner:
    p = parse_params({"virtual_slippage_ticks": 0, **params})
    v = variant or VariantConfig("V0")
    book = VirtualBook(ChargesConfig(), p.virtual_slippage_ticks, on_closed=lambda t, i: None)
    return VariantRunner(v, p, book, None, "paper", real=False)


def evaluate(runner: VariantRunner, view: FakeView, token=TOK):
    return runner.rules.mandatory(view.s(token, 2, 2), view.s(token, 5, 2), view.s(token, 15, 2))


def make_setup(runner, view, token=TOK):
    """Close the setup candle (10:00-10:02) and return the stock state."""
    view.set_now(SETUP_START + timedelta(minutes=2))
    runner.on_2m_close(token, evaluate(runner, view, token), view)
    return runner.stocks[token]


def trigger_entry(runner, view, token=TOK, price=101.05):
    """Trigger candle opens at 100.3 (bullish once above), then crosses the 101.0 trigger."""
    forming(view, token, 100.3)
    runner.on_tick(token, tick(view, token, 100.9, SETUP_START + timedelta(minutes=2, seconds=20)), view)
    runner.on_tick(token, tick(view, token, price, SETUP_START + timedelta(minutes=2, seconds=40)), view)
    return runner.stocks[token]
