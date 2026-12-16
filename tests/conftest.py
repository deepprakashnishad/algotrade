from __future__ import annotations

from datetime import date, datetime

import pytest

from algotrade.alerts import MemoryAlerter
from algotrade.app import TradingApp
from algotrade.clock import IST, FakeClock
from algotrade.config import config_from_dict
from algotrade.execution.paper import PaperBroker
from algotrade.marketdata.health import FeedHealth, FeedState
from algotrade.marketdata.store import MarketDataStore
from algotrade.models import Instrument, InstrumentType, Tick
from algotrade.risk.manager import RiskManager
from algotrade.risk.store import RiskStore
from algotrade.strategy.base import Strategy
from algotrade.strategy.options import OptionChain

DAY = date(2026, 12, 16)
EXPIRY = date(2026, 12, 22)

RELIANCE = Instrument(738561, "RELIANCE", "NSE", InstrumentType.EQ, 1, 0.05)
INFY = Instrument(408065, "INFY", "NSE", InstrumentType.EQ, 1, 0.05)
NIFTY = Instrument(256265, "NIFTY 50", "NSE", InstrumentType.INDEX, 1, 0.05)


def nifty_options() -> list[Instrument]:
    out = []
    tok = 10_000
    for strike in range(24000, 24550, 50):
        for t in (InstrumentType.CE, InstrumentType.PE):
            tok += 1
            out.append(Instrument(tok, f"NIFTY26DEC{strike}{t.value}", "NFO", t, 75, 0.05, "NIFTY",
                                  float(strike), EXPIRY, 1800))
    return out


def ist(hh: int, mm: int, ss: int = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=IST)


def make_cfg(**over):
    raw = {
        "mode": "paper",
        "risk": {"max_trades_per_day": 3, "max_daily_loss": 1000.0, "max_open_positions": 2,
                 "cooldown_seconds": 60, "stale_tick_seconds": 30, "max_order_value": 1_000_000},
        "execution": {"entry_timeout_s": 10, "exit_retry_s": 5, "reconcile_interval_s": 15},
        "paper": {"slippage_ticks": 0},
        "instruments": [
            {"symbol": "NSE:RELIANCE", "timeframes": [1, 5], "quantity": 10},
            {"symbol": "NSE:INFY", "timeframes": [1], "quantity": 5},
            {"symbol": "NSE:NIFTY 50", "timeframes": [1, 3], "quantity": 1, "options_name": "NIFTY",
             "strike_step": 50},
        ],
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(raw.get(k), dict):
            raw[k] = {**raw[k], **v}
        else:
            raw[k] = v
    return config_from_dict(raw)


class Scripted(Strategy):
    """Test strategy: emits whatever signal factories are queued."""

    timeframes = (1,)
    tick_based = True

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.queue = []
        self.candles = []
        self.closed = []

    def on_candle(self, ctx, candle):
        self.candles.append(candle)

    def on_tick(self, ctx, tick):
        out = []
        while self.queue:
            out.append(self.queue.pop(0)(ctx, tick))
        return out

    def on_position_closed(self, ctx, token, net_pnl, reason, record=None):
        self.closed.append((token, net_pnl, reason))


class Harness:
    def __init__(self, tmp_path, cfg=None, start=ist(9, 30), db=None):
        self.cfg = cfg or make_cfg()
        self.clock = FakeClock(start)
        self.alerts = MemoryAlerter()
        self.health = FeedHealth(stale_after_s=self.cfg.risk.stale_tick_seconds)
        self.store = MarketDataStore(self.health)
        self.db_path = db or (tmp_path / "risk.sqlite")
        self.risk_store = RiskStore(self.db_path)
        self.risk = RiskManager(self.cfg.risk, self.cfg.session, self.risk_store, self.clock, self.alerts)
        self.broker = PaperBroker(self.store.ltp, self.clock, self.cfg.paper.slippage_ticks,
                                  self.cfg.paper.partial_fill_ratio)
        self.options = nifty_options()
        icfg = {}
        for inst, ic in zip((RELIANCE, INFY, NIFTY), self.cfg.instruments):
            self.store.add_instrument(inst, ic.timeframes)
            icfg[inst.token] = ic
        self.app = TradingApp(self.cfg, self.clock, self.store, self.broker, self.risk, self.alerts,
                              OptionChain(self.options), icfg)
        self.engine = self.app.engine
        self.strat = Scripted("scripted", [RELIANCE.token, INFY.token, NIFTY.token])
        self.app.strategies.add(self.strat)
        self.app.post_feed_state(FeedState.CONNECTED)
        self.app.step()

    def tick(self, inst, price, advance: float = 1.0, volume=None):
        self.clock.advance(advance)
        t = Tick(inst.token, price, self.clock.now(), self.clock.monotonic_ns(), volume)
        self.app.post_ticks([t])
        self.app.step()
        return t

    def opt(self, strike, typ):
        return next(o for o in self.options if o.strike == strike and o.instrument_type.value == typ)

    def signal(self, *args, **kw):
        self.strat.queue.append(lambda ctx, tick: ctx.signal(*args, **kw))

    def advance(self, seconds):
        """Advance time, running the timer every second."""
        for _ in range(int(seconds)):
            self.clock.advance(1)
            self.app.step()


@pytest.fixture
def h(tmp_path):
    hh = Harness(tmp_path)
    yield hh
    hh.risk_store.close()
