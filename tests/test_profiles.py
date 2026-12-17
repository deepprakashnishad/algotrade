"""Strategies name roles; the config chooses the candles. Profiles, single-timeframe
strategies, several instances of one strategy, and daily/weekly/monthly candles."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from algotrade.app import plan_strategies
from algotrade.clock import IST
from algotrade.config import ConfigError, config_from_dict
from algotrade.marketdata.candles import CandleBuilder, bucket_end, bucket_start, resample
from algotrade.marketdata.kite_feed import HistoricalLoader, history_days
from algotrade.marketdata.store import MarketDataStore
from algotrade.models import Candle, Direction, Tick
from algotrade.strategies.mtf_adx import MtfAdxPullbackStrategy
from algotrade.journal import StrategyDB
from algotrade.strategy.base import Strategy
from algotrade.strategy.instances import instances
from algotrade.strategy.stops import FixedStop
from algotrade.timeframes import DAY_MIN, DEFAULT_PROFILES, MONTH_MIN, WEEK_MIN, parse_profile

from .conftest import RELIANCE, Harness, ist
from .strategy_fixtures import minute_candles, trading_days

OPEN, CLOSE = ist(9, 15).time(), ist(15, 30).time()
MTF = "algotrade.strategies.mtf_adx:MtfAdxPullbackStrategy"
ONE = "tests.test_profiles:OneTimeframe"


class OneTimeframe(Strategy):
    roles = ("EXECUTION",)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.seen = []

    @classmethod
    def history_candles(cls, params):
        return {"EXECUTION": params.get("lookback", 50)}

    def on_candle(self, ctx, candle):
        self.seen.append((candle.timeframe, len(ctx.candles(candle.token, "EXECUTION"))))
        return ctx.signal(candle.token, Direction.BULLISH, FixedStop(points=10), candle=candle)


class HardCoded(Strategy):
    timeframes = (5,)


def names(params, klass=OneTimeframe, profiles=DEFAULT_PROFILES):
    out = instances({"name": "s", "params": params}, klass, profiles)
    return {i.name: {r: str(tf) for r, tf in i.timeframes.items()} for i in out}


# ---------------------------------------------------------------- instances
def test_all_four_profiles_run_side_by_side():
    got = names({"profiles": ["scalping", "intraday", "swing", "long-term"]}, MtfAdxPullbackStrategy)
    assert got == {
        "s:scalping": {"TREND": "15m", "PULLBACK": "5m", "EXECUTION": "2m"},
        "s:intraday": {"TREND": "60m", "PULLBACK": "15m", "EXECUTION": "5m"},
        "s:swing": {"TREND": "1d", "PULLBACK": "1h", "EXECUTION": "15m"},
        "s:long-term": {"TREND": "1M", "PULLBACK": "1w", "EXECUTION": "1d"},
    }


def test_single_timeframe_strategy_uses_the_profile_candle_or_the_configured_one():
    assert names({}) == {"s:scalping": {"EXECUTION": "2m"}}
    assert names({"profile": "swing"}) == {"s:swing": {"EXECUTION": "15m"}}
    assert names({"profile": "intraday", "timeframe": "10m"}) == {"s:intraday:10m": {"EXECUTION": "10m"}}


def test_one_strategy_on_several_timeframes():
    assert list(names({"profile": "intraday", "timeframes": ["5m", "15m"]})) == ["s:intraday:5m", "s:intraday:15m"]
    per_profile = {"profiles": ["intraday", "swing", "long-term"],
                   "timeframes": {"intraday": ["5m", "15m"], "swing": "1h"}}
    assert names(per_profile) == {
        "s:intraday:5m": {"EXECUTION": "5m"}, "s:intraday:15m": {"EXECUTION": "15m"},
        "s:swing:1h": {"EXECUTION": "1h"}, "s:long-term": {"EXECUTION": "1d"}}


@pytest.mark.parametrize("klass,params,message", [
    (MtfAdxPullbackStrategy, {"timeframe": "5m"}, "only works for a strategy that uses one timeframe"),
    (OneTimeframe, {"profile": "intraday", "timeframe": "1d"}, "squared off every day"),
    (OneTimeframe, {"profile": "weekly"}, "unknown trading profile"),
    (OneTimeframe, {"profile": "swing", "profiles": ["swing"]}, "either profile or profiles"),
    (OneTimeframe, {"timeframe": "5m", "timeframes": ["5m"]}, "either timeframe or timeframes"),
    (OneTimeframe, {"profiles": ["swing", "swing"]}, "each profile once"),
    (OneTimeframe, {"timeframes": ["60m", "1h"]}, None),
    (OneTimeframe, {"timeframes": ["5m", "5m"]}, "each timeframe once"),
    (OneTimeframe, {"timeframes": {"swing": "1h"}}, "not selected"),
    (OneTimeframe, {"timeframe": "soon"}, "invalid timeframe"),
    (HardCoded, {}, "must name the timeframe roles"),
])
def test_bad_selections_are_refused(klass, params, message):
    if message is None:  # 60m and 1h are the same candle
        message = "each timeframe once"
    with pytest.raises(ValueError, match=message):
        instances({"name": "s", "params": params}, klass, DEFAULT_PROFILES)


def cfg(strategies, **raw):
    return config_from_dict({"strategies": strategies, **raw})


def test_plan_collects_candles_and_history_for_every_instance():
    [mtf, one] = plan_strategies(cfg([
        {"name": "mtf", "class": MTF, "params": {"profiles": ["scalping", "swing"]}},
        {"name": "one", "class": ONE, "params": {"profile": "swing", "timeframes": ["1h", "1d"], "lookback": 70}}]))
    assert mtf.timeframes == [2, 5, 15, 60, 1440]
    assert mtf.history() == {2: 250, 5: 100, 15: 250, 60: 100, 1440: 60}  # 15m: EXECUTION of swing needs the most
    assert one.history() == {60: 70, 1440: 70}


def test_profile_changes_in_the_config_reach_the_strategy():
    c = cfg([{"name": "mtf", "class": MTF, "params": {"profile": "swing"}}],
            trading_profiles={"swing": {"trend": "1w", "pullback": "1d", "execution": "30m", "last_entry": "14:00"}})
    assert set(c.trading_profiles) == set(DEFAULT_PROFILES)  # the other three are still there
    [plan] = plan_strategies(c)
    [inst] = plan.instances
    s = plan.klass(inst.name, [], inst.params)
    assert (s.name, s.timeframes) == ("mtf:swing", (30, 1440, 10080))
    assert s.p.last_entry.isoformat() == "14:00:00"
    own = plan.klass("x", [], {**inst.params, "last_entry": "13:00"})
    assert own.p.last_entry.isoformat() == "13:00:00"  # the strategy's own window wins


def test_unsupported_candles_are_refused_at_startup():
    with pytest.raises(ConfigError, match="no 7m history"):
        plan_strategies(cfg([{"name": "one", "class": ONE, "params": {"profile": "intraday", "timeframe": "7m"}}]))


@pytest.mark.parametrize("profile", ["swing", "long-term"])
def test_live_mode_refuses_overnight_profiles(monkeypatch, profile):
    c = cfg([{"name": "mtf", "class": MTF, "params": {"profiles": ["scalping", profile]}}])
    c.mode = "live"  # only the plan is checked: nothing here can reach a broker
    with pytest.raises(ConfigError, match=f"live trading is not available for profile {profile}"):
        plan_strategies(c)


@pytest.mark.parametrize("bad,message", [
    ({"name": "swing", "product": "MIS"}, "product must be CNC"),
    ({"name": "scalping", "product": "CNC"}, "product must be CNC"),
    ({"name": "intraday", "trend": "1M", "pullback": "1w", "execution": "1d"}, "squared off every day"),
])
def test_inconsistent_profiles_are_refused(bad, message):
    with pytest.raises(ValueError, match=message):
        parse_profile(bad)


def test_two_instances_of_one_strategy_trade_on_their_own_candles(tmp_path):
    h = Harness(tmp_path, start=ist(9, 29, 50))
    h.store.add_instrument(RELIANCE, [5, 15])
    [plan] = plan_strategies(cfg([{"name": "one", "class": ONE, "params": {
        "profiles": ["intraday", "swing"], "timeframes": {"intraday": "5m"}}}]))
    for inst in plan.instances:
        h.app.add_strategy(plan.klass(inst.name, [RELIANCE.token], inst.params))
    h.tick(RELIANCE, 2500.0)
    h.advance(12)  # 09:30: the 5m and the 15m candle close together
    five, fifteen = (h.app.strategies.get(i.name) for i in plan.instances)
    assert [tf for tf, _ in five.seen] == [5] and [tf for tf, _ in fifteen.seen] == [15]
    [p] = h.engine.active()  # still one position per stock, whoever asks first
    assert (p.strategy, p.product) == ("one:intraday:5m", "MIS")
    assert "averaging disabled" in h.engine.rejections[-1][1]
    h.risk_store.close()


# ------------------------------------------------- daily, weekly, monthly candles
@pytest.mark.parametrize("tf,start,end", [
    (60, ist(13, 15), ist(14, 15)),
    (DAY_MIN, ist(0, 0), ist(15, 30)),
    (WEEK_MIN, ist(0, 0, day=date(2026, 12, 14)), ist(15, 30, day=date(2026, 12, 18))),
    (MONTH_MIN, ist(0, 0, day=date(2026, 12, 1)), ist(15, 30, day=date(2026, 12, 31))),
])
def test_candle_boundaries(tf, start, end):
    now = ist(14, 0)  # Wednesday 2026-12-16
    assert bucket_start(now, tf, OPEN, CLOSE) == start
    assert bucket_end(start, tf) == end


def test_month_ends_on_its_last_weekday():
    assert bucket_end(ist(0, 0, day=date(2027, 1, 1)), MONTH_MIN).date() == date(2027, 1, 29)  # the 31st is a Sunday


def test_weekly_candle_grows_over_the_week():
    """It used to start a new 'weekly' candle every day."""
    b = CandleBuilder(1, WEEK_MIN)
    done = []
    for i, px in enumerate((100, 108, 95, 103, 104)):
        day = date(2026, 12, 14) + timedelta(days=i)
        done += b.on_tick(Tick(1, px, ist(10, 0, day=day), 0)).completed
        done += b.close_due(ist(15, 31, day=day)).completed
    [c] = done
    assert (c.start, c.open, c.high, c.low, c.close) == (ist(0, 0, day=date(2026, 12, 14)), 100, 108, 95, 104)


def test_unfinished_daily_candle_from_history_is_continued():
    store = MarketDataStore()
    store.add_instrument(RELIANCE, [2, DAY_MIN])
    tok, now = RELIANCE.token, ist(11, 0, 30)
    yesterday = Candle(tok, DAY_MIN, ist(0, 0, day=date(2026, 12, 15)), 90, 99, 89, 98, 10, True)
    today = Candle(tok, DAY_MIN, ist(0, 0), 100, 120, 95, 110, 10, False)
    assert store.preload(tok, DAY_MIN, [yesterday, today], now) == 1
    assert store.preload(tok, 2, [Candle(tok, 2, ist(10, 59), 1, 1, 1, 1, 1, False)], now) == 0
    assert store.forming(tok, 2) is None  # short candles are left to gap recovery
    store.on_tick(Tick(tok, 112, ist(11, 1), 0))
    f = store.forming(tok, DAY_MIN)
    assert (f.open, f.high, f.low, f.close) == (100, 120, 95, 112)
    [c] = [c for c in store.close_due(ist(15, 30, 2))[0] if c.timeframe == DAY_MIN]
    assert (c.open, c.high, c.low, c.close) == (100, 120, 95, 112)
    assert [x.start.date().day for x in store.candles(tok, DAY_MIN)] == [15, 16]


class DailyKite:
    def __init__(self, days):
        self.days, self.calls = days, []

    def historical_data(self, token, start, end, interval):
        self.calls.append((interval, start))
        return [{"date": c.start, "open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume}
                for c in self.days if start <= c.start <= end]


def test_monthly_history_is_built_from_daily_candles():
    days = [Candle(1, DAY_MIN, datetime(d.year, d.month, d.day, tzinfo=IST), 100 + i, 101 + i, 99 + i, 100.5 + i, 5, True)
            for i, d in enumerate(trading_days(date(2026, 12, 16), 120))]
    kite = DailyKite(days)
    now = ist(10, 0)
    got = HistoricalLoader(kite, 0).load(RELIANCE, MONTH_MIN, now, 95)
    assert {c[0] for c in kite.calls} == {"day"}
    assert kite.calls[0][1].day == 1  # whole months only
    assert [c.start.strftime("%Y-%m-%d") for c in got] == ["2026-09-01", "2026-10-01", "2026-11-01"]
    nov = [d for d in days if d.start.month == 11]
    assert (got[-1].open, got[-1].high, got[-1].low, got[-1].close, got[-1].volume) == (
        nov[0].open, max(d.high for d in nov), min(d.low for d in nov), nov[-1].close, 5 * len(nov))
    forming = HistoricalLoader(kite, 0).load(RELIANCE, MONTH_MIN, now, 95, keep_forming=True)[-1]
    assert forming.start.month == 12 and not forming.complete
    assert history_days(MONTH_MIN, 60) >= 61 * 30.5


def test_days_resample_into_weeks():
    minutes = minute_candles(1, trading_days(date(2026, 12, 19), 10), seed=3)
    direct = resample(minutes, WEEK_MIN)
    via_days = resample(resample(minutes, DAY_MIN), WEEK_MIN)
    key = [(c.start, c.open, c.high, c.low, c.close, c.volume, c.complete) for c in direct]
    assert key == [(c.start, c.open, c.high, c.low, c.close, c.volume, c.complete) for c in via_days]
    assert len(key) == 2 and all(c.complete for c in direct)


# ---------------------------------------------------------------- journal
def test_profiles_do_not_overwrite_each_others_setups(tmp_path):
    db = StrategyDB(tmp_path / "s.sqlite", "paper")
    for profile in ("scalping", "swing"):
        db.record_setup("V0", 1, "AAA", ist(10, 15), "REJECTED", ["X"], {}, profile)
    db.flush()
    assert len(db.query("SELECT * FROM setups")) == 2
    assert db.setup_used("swing", "V0", 1, ist(10, 15)) and not db.setup_used("intraday", "V0", 1, ist(10, 15))
    db.close()


def test_older_journal_is_migrated_without_losing_setups(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE setups (variant TEXT, token INTEGER, symbol TEXT, setup_start TEXT, trading_date TEXT, "
                "run_mode TEXT, outcome TEXT, reasons TEXT, details TEXT, updated_at TEXT, "
                "PRIMARY KEY (run_mode, variant, token, setup_start))")
    old.execute("INSERT INTO setups VALUES('V0',1,'AAA','t','d','paper','EXPIRED','[]','{}','u')")
    old.commit()
    old.close()
    for _ in range(2):  # the second open must not migrate again
        db = StrategyDB(path, "paper")
        [row] = db.query("SELECT * FROM setups")
        assert (row["symbol"], row["outcome"], row["profile"]) == ("AAA", "EXPIRED", "")
        db.close()
