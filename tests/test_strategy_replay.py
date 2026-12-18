"""Replay, journal and reports for a strategy that is not MTF_ADX_PULLBACK.
Hand-made or synthetic prices only; nothing here says anything about profit."""

from __future__ import annotations

import csv
import json
import time
from datetime import date, datetime, timedelta

import pytest

from algotrade import __main__, reports
from algotrade.config import ChargesConfig, load_config
from algotrade.dashboard import OfflineApp, build_dashboard
from algotrade.execution.charges import round_trip_charges
from algotrade.journal import StrategyDB
from algotrade.marketdata.candles import resample
from algotrade.models import Candle, Direction, Instrument, InstrumentType, Side
from algotrade.replay import fetch_history
from algotrade.strategies.mtf_adx import MtfAdxPullbackStrategy
from algotrade.strategy.base import Strategy
from algotrade.strategy.instances import replay_instance
from algotrade.strategy.options import OptionExecution
from algotrade.strategy.stops import FixedStop, PriceRef, StructureStop, Target, TrailingStop
from algotrade.strategy_replay import run_strategy_replay
from algotrade.timeframes import DAY_MIN, DEFAULT_PROFILES

from . import test_overnight as overnight
from .conftest import INFY, NIFTY, RELIANCE, Harness, ist, make_cfg
from .strategy_fixtures import minute_candles, trading_days
from .test_replay_history import LAST, NOW, FakeKite

UP, DOWN = Direction.BULLISH, Direction.BEARISH
WED, THU = date(2026, 12, 16), date(2026, 12, 17)
STOCK = Instrument(7, "ABC", "NSE", InstrumentType.EQ, 1, 0.05)
OTHER = Instrument(8, "XYZ", "NSE", InstrumentType.EQ, 1, 0.05)


class Planned(Strategy):
    """Does what the test says, at the candle close or tick the test names."""

    roles = ("EXECUTION",)
    version = "7"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.at = self.params["at"]  # "HH:MM" candle close -> fn(ctx, token)
        self.closed = self.params.get("closed", [])

    @classmethod
    def history_candles(cls, params):
        return {"EXECUTION": params.get("warmup", 0)}

    def on_candle(self, ctx, candle):
        fn = self.at.get(f"{ctx.now():%H:%M}") or self.at.get(f"{ctx.now():%d %H:%M}")
        return fn(ctx, candle.token) if fn else None

    def on_position_closed(self, ctx, token, net_pnl, reason, record=None):
        self.closed.append((token, reason))


class PlannedTicks(Planned):
    tick_based = True

    def on_candle(self, ctx, candle):
        return None

    def on_tick(self, ctx, tick):
        fn = self.at.get(f"{ctx.now():%H:%M:%S}")
        return fn(ctx, tick.token) if fn else None


def bars(changes=None, day=WED, price=100.0, until=(15, 30), token=7, frm=(9, 15)) -> list[Candle]:
    """Flat 1-minute bars. ``changes``: "HH:MM" -> (open, high, low, close); the last close carries on."""
    out, t, px = [], ist(*frm, day=day), price
    while t < ist(*until, day=day):
        o, h, l, c = (changes or {}).get(f"{t:%H:%M}", (px,) * 4)
        out.append(Candle(token, 1, t, o, h, l, c, 1000, True))
        px = c
        t += timedelta(minutes=1)
    return out


def buy(direction=UP, **kw):
    kw = {"stop": FixedStop(points=2), **kw}
    return lambda ctx, token: ctx.signal(token, direction, key_anchor=ctx.now(), **kw)


def replay(at, data, profile="intraday", timeframe="1m", klass=Planned, slip=0, cfg=None, params=None, **kw):
    cfg = cfg or make_cfg(paper={"slippage_ticks": slip})
    data = data if isinstance(data, dict) else {"ABC": data}
    closed = []
    entry = {"name": "planned", "params": {"at": at, "closed": closed, **(params or {})}}
    inst = replay_instance(entry, klass, DEFAULT_PROFILES, profile, timeframe)
    res = run_strategy_replay(klass, inst, "planned", cfg, {"ABC": STOCK, "XYZ": OTHER}, data, **kw)
    res.closed = closed
    return res


def one(res) -> dict:
    assert len(res.trades) == 1, (res.trades, res.rejections)
    return res.trades[0]


def hhmm(ts: str) -> str:
    return datetime.fromisoformat(ts).strftime("%H:%M")


# ------------------------------------------------------------------- fills
def test_a_candle_signal_fills_at_the_next_open_with_slippage():
    res = replay({"10:00": buy(target=Target(points=3), reason="because")},
                 bars({"10:00": (101, 101, 101, 101), "10:05": (101, 105, 101, 105)}), slip=1)
    t = one(res)
    assert (t["entry_price"], hhmm(t["entry_ts"]), t["theoretical_entry"]) == (101.05, "10:00", 100)
    assert t["entry_slippage"] == pytest.approx(1.05)
    # the underlying reference is the price at the signal: stop 98, target 103; sold one tick below
    assert (t["initial_stop"], t["exit_price"], t["exit_reason"]) == (98, 102.95, "TARGET")
    assert (t["mode"], t["variant"], t["strategy_id"], t["strategy_version"], t["direction"], t["profile"]) == (
        "REPLAY", "V0", "planned", "7", "BUY", "intraday")
    assert t["details"]["reason"] == "because" and t["details"]["hypothetical"] is True
    assert res.signals == 1 and not res.rejections and res.closed == [(7, "TARGET")]


def test_a_short_trade():
    t = one(replay({"10:00": buy(DOWN, target=Target(rr=2))}, bars({"10:05": (100, 100.5, 95, 95)})))
    assert (t["direction"], t["exit_price"], t["initial_risk"], t["gross_r"]) == ("SELL", 96, 2, 2)
    assert t["gross_pnl"] == pytest.approx(4) and t["net_pnl"] < 4
    assert t["mfe_r"] == 2, "what the price did after the target doesn't count"
    assert t["mae_r"] == -0.25


def test_the_stop_is_assumed_when_one_bar_touches_both():
    t = one(replay({"10:00": buy(target=Target(points=2))}, bars({"10:05": (100, 103, 97, 103)})))
    assert (t["exit_reason"], t["exit_price"], t["ambiguous"]) == ("STOP_LOSS", 98, 1)


def test_a_gap_through_the_stop_fills_at_the_open():
    t = one(replay({"10:00": buy()}, bars({"10:05": (95, 96, 94, 96)})))
    assert (t["exit_price"], t["exit_reason"], t["ambiguous"]) == (95, "STOP_LOSS", 0)


def test_a_trailing_stop_counts_from_the_next_bar():
    stop = TrailingStop(initial_points=2, trail_points=1)
    # 10:05 rises to 105 and dips to 103 in one bar: the order is unknown, so the stop of 104 starts after it
    t = one(replay({"10:00": buy(stop=stop)}, bars({"10:05": (100, 105, 99.5, 104.5), "10:06": (104.5, 104.6, 103, 103)})))
    assert (t["exit_price"], hhmm(t["exit_ts"]), t["final_stop"], t["initial_stop"]) == (104, "10:06", 104, 98)
    assert t["exit_reason"] == "PROFIT_LOCK_STOP"
    assert [s[1:] for s in t["details"]["stop_history"]][-1][1:] == (104, "TRAIL")


def test_a_stop_on_the_traded_price_starts_from_the_fill():
    data = bars({"10:00": (101, 101, 101, 101), "10:05": (101, 101, 98.5, 98.5)})
    t = one(replay({"10:00": buy(stop=FixedStop(points=2, ref=PriceRef.TRADED))}, data))
    assert (t["initial_stop"], t["exit_price"]) == (99, 99)
    assert one(replay({"10:00": buy()}, data))["exit_reason"] != "STOP_LOSS"  # 98 from the signal price


def test_a_limit_entry_waits_for_its_price_then_expires():
    limit = {"limit_price": 99.5, "entry_timeout_s": 300}
    data = bars({"10:03": (100, 103, 99, 100)})
    t = one(replay({"10:00": buy(target=Target(points=2), **limit)}, data))
    assert t["entry_price"] == 99.5 and t["entry_mode"] == "LIMIT"
    assert t["exit_reason"] != "TARGET", "the high may have come before the fill"
    late = replay({"10:00": buy(**limit)}, bars({"10:06": (100, 100, 99, 100)}))
    assert not late.trades and late.rejections == {"order not filled": 1}
    assert late.closed == [(7, "ENTRY_NOT_FILLED")]


def test_no_entry_beyond_the_max_price():
    res = replay({"10:00": buy(max_price=100.5)}, bars({"10:00": (101, 101, 101, 101)}))
    assert not res.trades and res.rejections == {"order not filled: price beyond max entry price": 1}


def test_no_entry_short_of_the_min_price():
    """A gap towards the stop would leave less risk than the strategy accepts: no entry."""
    res = replay({"10:00": buy(min_price=99.5)}, bars({"10:00": (99, 99, 99, 99)}))
    assert not res.trades and res.rejections == {"order not filled: price short of min entry price": 1}
    ok = replay({"10:00": buy(min_price=99.5)}, bars({"10:00": (100, 100, 100, 100)}))
    assert len(ok.trades) == 1


def test_a_strategy_exit_fills_at_the_next_open():
    at = {"10:00": buy(), "10:10": lambda ctx, token: ctx.exit(token, "rule") and None}
    t = one(replay(at, bars({"10:10": (101, 101, 101, 101)})))
    assert (t["exit_price"], hhmm(t["exit_ts"]), t["exit_slippage"]) == (101, "10:10", -1)
    assert t["details"]["broker_exit_reason"] == "STRATEGY:rule"


def test_a_tick_strategy_trades_at_the_bar_open_and_close():
    data = bars({"10:00": (101, 103, 101, 102)})
    res = replay({"10:00:00": buy()}, data, klass=PlannedTicks)
    assert one(res)["entry_price"] == 101
    res = replay({"10:00:59": buy()}, data, klass=PlannedTicks)
    assert one(res)["entry_price"] == 102 and one(res)["theoretical_entry"] == 102


def test_a_signal_for_another_stock_waits_for_its_next_open():
    def cross(ctx, token):
        return ctx.signal(8, UP, FixedStop(points=2), key_anchor=ctx.now()) if token == 7 else None

    both = {"ABC": bars(), "XYZ": bars({"10:01": (101, 101, 101, 101)}, token=8)}
    t = one(replay({"10:00:59": cross}, both, klass=PlannedTicks))
    assert (t["symbol"], t["entry_price"], hhmm(t["entry_ts"])) == ("XYZ", 101, "10:01")


# ---------------------------------------------------------------- holding
def test_intraday_is_flat_the_same_day_and_swing_holds():
    data = bars() + bars({"09:15": (103, 103, 103, 103)}, day=THU)
    res = replay({"16 14:00": buy()}, data)
    t = one(res)
    assert (t["exit_reason"], t["trading_date"], t["exit_ts"][:10]) == ("SQUARE_OFF", "2026-12-16", "2026-12-16")
    assert hhmm(t["exit_ts"]) <= "15:10"

    at = {"16 14:00": buy(), "17 10:00": lambda ctx, token: ctx.exit(token, "rule") and None}
    t = one(replay(at, data, profile="swing"))
    assert (t["exit_ts"][:10], t["exit_price"]) == ("2026-12-17", 103)
    assert t["charges"] == pytest.approx(round_trip_charges(STOCK, Side.BUY, 1, 100, 103, ChargesConfig(),
                                                            delivery=True).total, abs=1e-3)


def test_intraday_is_flat_even_when_the_data_stops_early():
    t = one(replay({"16 10:00": buy()}, bars(until=(12, 0)) + bars(day=THU)))
    assert t["exit_ts"][:10] == "2026-12-16" and t["exit_reason"] == "SQUARE_OFF"


def test_no_new_entry_after_the_square_off_or_outside_the_window():
    res = replay({"15:20": buy(), "09:16": buy()}, bars())
    assert not res.trades and res.signals == 2 and sum(res.rejections.values()) == 2


def test_a_position_left_at_the_end_is_closed_and_says_so():
    t = one(replay({"10:00": buy()}, bars(), profile="swing"))
    assert t["exit_reason"] == "END_OF_DATA"


def test_overnight_shorts_are_refused():
    res = replay({"10:00": buy(DOWN)}, bars(), profile="swing")
    assert not res.trades and res.rejections == {"only bought shares can be held overnight": 1}


# -------------------------------------------------------------- not traded
def test_every_signal_not_traded_is_counted():
    twice = lambda ctx, token: [buy()(ctx, token), buy()(ctx, token)]  # noqa: E731
    res = replay({"10:00": twice, "10:05": buy(), "10:20": buy(execution=OptionExecution(moneyness=0))}, bars())
    assert len(res.trades) == 1 and res.signals == 4
    assert sum(res.rejections.values()) == 3
    assert "duplicate signal" in res.rejections and any("averaging" in r for r in res.rejections)
    res = replay({"10:00": buy(execution=OptionExecution(moneyness=0)), "10:01": buy(stop=StructureStop(level=101))}, bars())
    assert any("options can't be replayed" in r for r in res.rejections)
    assert any("wrong side" in r for r in res.rejections)


def test_an_error_in_the_strategy_ends_the_replay():
    def broken(ctx, token):
        raise RuntimeError("bug in the rules")

    with pytest.raises(RuntimeError, match="bug in the rules"):
        replay({"10:00": broken}, bars())


# ------------------------------------------------------------- what it sees
def test_it_sees_completed_candles_only():
    seen = {}

    def look(ctx, token):
        seen[f"{ctx.now():%H:%M}"] = (ctx.candles(token, "EXECUTION", 1)[-1], ctx.forming(token, "EXECUTION"),
                                      ctx.ltp(token))

    replay({"10:05": look}, bars({"10:04": (100, 101, 100, 101), "10:05": (150, 150, 150, 150)}), timeframe="5m")
    last, forming, ltp = seen["10:05"]
    assert (last.start, last.close, last.complete) == (ist(10, 0), 101, True)
    assert forming is None and ltp == 101


class Follower(Strategy):
    """Not a trading idea: buys a rising candle so that a replay has trades."""

    roles = ("TREND", "EXECUTION")

    @classmethod
    def history_candles(cls, params):
        return {"TREND": 5, "EXECUTION": 20}

    def on_start(self, ctx):
        for t in self.tokens:
            assert len(ctx.candles(t, "TREND")) >= 5 and len(ctx.candles(t, "EXECUTION")) >= 20

    def on_candle(self, ctx, c):
        trend = ctx.candles(c.token, "TREND", 1)[-1]
        if c.timeframe == self.minutes("EXECUTION") and c.close > c.open and c.close > trend.close:
            return ctx.signal(c.token, UP, FixedStop(percent=0.3), Target(rr=2), candle=c)


class FollowerOne(Follower):
    roles = ("EXECUTION",)

    @classmethod
    def history_candles(cls, params):
        return {"EXECUTION": 20}

    def on_start(self, ctx):
        pass

    def on_candle(self, ctx, c):
        if c.close > c.open:
            return ctx.signal(c.token, UP, FixedStop(percent=0.3), Target(rr=2), candle=c)


@pytest.fixture(scope="module")
def market():
    return minute_candles(7, trading_days(THU, 12), seed=3)


def follow(data, profile="intraday", klass=Follower, **kw):
    inst = replay_instance({"name": "follower", "params": {}}, klass, DEFAULT_PROFILES, profile)
    return run_strategy_replay(klass, inst, "follower", make_cfg(), {"ABC": STOCK}, {"ABC": data}, **kw)


def test_later_prices_never_change_earlier_trades(market):
    full = follow(market).trades
    cut = market[len(market) * 3 // 4].start
    part = follow([b for b in market if b.start < cut]).trades
    done = [t for t in full if datetime.fromisoformat(t["exit_ts"]) < cut]
    assert len(done) > 5
    for t in part + done:
        del t["sample"]  # which days are out of sample depends on the period
    assert part[:len(done)] == done


def test_without_a_start_date_it_waits_for_enough_history(market):
    res = follow(market)
    # 20 candles of 15m are there before 5 candles of the trend role or the other way round: both must be
    first = res.days[0]
    before = [b for b in market if b.start.date() < first]
    inst = replay_instance({"name": "f", "params": {}}, Follower, DEFAULT_PROFILES, "intraday")
    for role, n in (("TREND", 5), ("EXECUTION", 20)):
        assert len([c for c in resample(before, inst.timeframes[role].minutes) if c.complete]) >= n
    with pytest.raises(ValueError, match="not enough data"):
        follow(market[:20])


def test_kite_history_with_ready_made_candles():
    kite = FakeKite(minute_candles(7, trading_days(LAST + timedelta(days=1), 30), seed=19, drift=0.03))
    inst = replay_instance({"name": "f", "params": {}}, Follower, DEFAULT_PROFILES, "intraday")
    need = {tf.minutes: Follower.history_candles({})[r] for r, tf in inst.timeframes.items()}
    first = LAST - timedelta(days=6)
    data, native = fetch_history(kite, {"ABC": STOCK}, first, LAST, need, NOW, min_interval_s=0)
    res = run_strategy_replay(Follower, inst, "f", make_cfg(), {"ABC": STOCK}, data, native, first)
    assert res.days[0] >= first and res.days[-1] == LAST and res.trades
    assert min(t["trading_date"] for t in res.trades) >= first.isoformat()


def test_a_daily_candle_strategy_acts_the_next_day_on_a_tick():
    seen = []

    class Daily(PlannedTicks):
        def on_candle(self, ctx, candle):
            return buy()(ctx, candle.token)  # at 15:30: too late to trade

        def on_tick(self, ctx, tick):
            if f"{ctx.now():%d %H:%M:%S}" == "17 10:00:00":
                seen.append(ctx.candles(tick.token, "EXECUTION")[-1])
                return buy()(ctx, tick.token)

    data = bars({"15:29": (100, 100, 100, 104)}) + bars(day=THU, price=104)
    res = replay({}, data, profile="long-term", timeframe="1d", klass=Daily)
    t = one(res)
    assert seen[0].close == 104 and seen[0].timeframe == DAY_MIN
    assert (t["entry_ts"][:16], t["entry_price"]) == ("2026-12-17T10:00", 104)
    assert res.rejections == {"outside the strategy's entry window": 2}


def test_several_timeframes_need_a_choice():
    entry = {"name": "f", "params": {"profile": "swing", "timeframes": ["15m", "1h"]}}
    with pytest.raises(ValueError, match="choose one of 15m, 1h"):
        replay_instance(entry, FollowerOne, DEFAULT_PROFILES, "swing")
    assert str(replay_instance(entry, FollowerOne, DEFAULT_PROFILES, "swing", "1h").timeframes["EXECUTION"]) == "1h"


# ------------------------------------------------------- paper app -> journal
@pytest.fixture
def app(tmp_path):
    h = Harness(tmp_path, make_cfg(risk={"cooldown_seconds": 0, "max_open_positions": 3}), start=ist(10, 0))
    h.app.journal = StrategyDB(tmp_path / "journal.sqlite", "paper")
    for inst in (RELIANCE, INFY):
        h.store.add_instrument(inst, [5, 60])
    h.app.add_strategy(Planned("mine:intraday", [RELIANCE.token, INFY.token], {"profile": "intraday", "at": {}}), "mine")
    yield h
    h.app.journal.close()
    h.risk_store.close()


def open_trade(h, inst, price, direction=UP, **kw):
    h.tick(inst, price)
    ctx = h.app.strategies.context("mine:intraday")
    ok, why = ctx.submit(ctx.signal(inst.token, direction, FixedStop(points=10), key_anchor=ctx.now(), **kw))
    assert ok, why
    h.tick(inst, price)


def test_paper_trades_are_journalled(app):
    open_trade(app, RELIANCE, 2500, target=Target(points=30), reason="why not")
    app.tick(RELIANCE, 2495)
    app.tick(RELIANCE, 2531)
    for _ in range(3):
        app.tick(RELIANCE, 2531)
    app.app.journal.flush()
    (t,) = app.app.journal.query("SELECT * FROM trades")
    assert (t["strategy_id"], t["mode"], t["run_mode"], t["variant"], t["profile"], t["strategy_version"]) == (
        "mine", "REAL", "paper", "V0", "intraday", "7")
    assert (t["direction"], t["symbol"], t["entry_price"], t["initial_stop"], t["exit_reason"]) == (
        "BUY", "RELIANCE", 2500, 2490, "TARGET")
    assert t["mae_r"] == -0.5 and t["mfe_r"] >= 3.1 and t["net_r"] < t["gross_r"]
    assert json.loads(t["details"])["reason"] == "why not"
    assert json.loads(t["timeframes"]) == {"EXECUTION": str(DEFAULT_PROFILES["intraday"].execution)}


def test_the_live_state_shows_stocks_and_positions_of_any_strategy(app):
    role = app.app.snapshot()["strategies"]["mine:intraday"]["watched"][0]["candles"]["EXECUTION"]
    assert role == {"count": 0, "need": 0, "start": None, "close": None}
    open_trade(app, RELIANCE, 2500, target=Target(points=30))
    app.tick(RELIANCE, 2510)
    s = app.app.snapshot()
    (p,) = s["positions"]
    assert (p["strategy"], p["symbol"], p["side"], p["qty"] > 0) == ("mine:intraday", "RELIANCE", "BUY", True)
    assert (p["entry_price"], p["stop"], p["target"], p["ltp"], p["stop_on"]) == (2500, 2490, 2530, 2510, None)
    assert 0 < p["pnl"] < 10 * p["qty"]  # after estimated charges
    assert p["pnl"] == s["unrealized"]  # opened today, so the same as today's change
    watched = {w["symbol"]: w for w in s["strategies"]["mine:intraday"]["watched"]}
    assert watched["RELIANCE"]["in_position"] and not watched["INFY"]["in_position"]
    assert watched["RELIANCE"]["ltp"] == 2510
    json.dumps(s, default=str)


def test_a_strategy_with_its_own_journal_is_not_written_twice(app, monkeypatch):
    assert MtfAdxPullbackStrategy.own_journal and not Strategy.own_journal
    monkeypatch.setattr(Planned, "own_journal", True)
    open_trade(app, RELIANCE, 2500)
    for _ in range(4):
        app.tick(RELIANCE, 2480)
    app.app.journal.flush()
    assert not app.engine.active() and app.app.journal.query("SELECT * FROM trades") == []


def test_a_journal_problem_does_not_stop_trading(app, monkeypatch):
    def broken(row):
        raise OSError("disk full")

    monkeypatch.setattr(app.app.journal, "journal_trade", broken)
    open_trade(app, RELIANCE, 2500)
    for _ in range(4):
        app.tick(RELIANCE, 2480)
    assert not app.engine.active()
    assert any("missing from the journal" in a.title for a in app.alerts.alerts)


def test_a_trade_held_overnight_is_journalled_after_a_restart(tmp_path):
    def start(when):
        h = overnight.harness(tmp_path, start=when)
        h.app.journal = StrategyDB(tmp_path / "journal.sqlite", "paper")
        return h

    h = start(ist(14, 0))
    overnight.buy(h, "swing", reason="held", target=Target(points=100))
    h.tick(RELIANCE, 2540)
    h.advance(1)
    h.app.journal.close()
    h.risk_store.close()
    h = start(ist(9, 20, day=THU))
    h.app.startup_checks()
    for _ in range(5):
        h.tick(RELIANCE, 2610)
    h.app.journal.flush()
    (t,) = h.app.journal.query("SELECT * FROM trades")
    assert (t["strategy_id"], t["profile"], t["exit_reason"], t["initial_stop"]) == ("swing", "swing", "TARGET", 2450)
    assert t["entry_ts"][:10] == "2026-12-16" and t["exit_ts"][:10] == "2026-12-17"
    assert json.loads(t["details"])["reason"] == "held"
    h.app.journal.close()
    h.risk_store.close()


def test_an_option_trade_has_no_r_when_its_stop_watches_the_index(tmp_path):
    h = Harness(tmp_path)
    h.app.journal = StrategyDB(tmp_path / "journal.sqlite", "paper")
    option = h.opt(24200, "CE")
    h.tick(option, 100)
    h.signal(NIFTY.token, UP, FixedStop(points=20), execution=OptionExecution(moneyness=0))
    for price in (24200, 24200, 24170, 24170):
        h.tick(NIFTY, price)
        h.tick(option, 100 if price == 24200 else 90)
    h.app.journal.flush()
    (t,) = h.app.journal.query("SELECT * FROM trades")
    assert t["symbol"] == option.tradingsymbol and t["net_pnl"] < 0
    assert t["net_r"] is None and t["initial_stop"] is None and t["exit_reason"] == "STOP_LOSS"
    reports.summary_markdown(reports.load_rows(h.app.journal))
    h.app.journal.close()
    h.risk_store.close()


# ------------------------------------------------------------------ reports
def test_reports_keep_strategies_apart(tmp_path, market):
    db = StrategyDB(tmp_path / "j.sqlite", "paper")
    for name, klass in (("alpha", Follower), ("beta", FollowerOne)):
        for row in follow(market, klass=klass).trades[:8]:
            db.journal_trade({**row, "trade_id": f"{name}-{row['trade_id']}", "strategy_id": name})
    db.flush()
    rows = reports.load_rows(db)
    both = reports.performance(db, {}, "V0")
    assert len(both["by_strategy"]) == 2 and both["by_variant"] == []
    alone = reports.performance(db, {"strategy_id =": "alpha"}, "V0")
    assert alone["metrics"]["trades"] == 8 and [v["group"] for v in alone["by_variant"]] == ["V0"]
    text = reports.summary_markdown(rows)
    assert "alpha" in text and "beta" in text
    for name in reports.REPORTS:
        reports.report_csv(rows, name)  # none may assume MTF details
    reports.write_all(rows, tmp_path / "out")
    db.close()


def test_the_journal_gets_the_direction_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    StrategyDB(path, "paper").close()
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE trades DROP COLUMN direction")
    con.commit()
    con.close()
    db = StrategyDB(path, "paper")
    assert db.query("SELECT direction FROM trades") == []
    db.close()


# ---------------------------------------------------------------------- CLI
def write_csv(folder, candles, name="ABC"):
    folder.mkdir(exist_ok=True)
    with open(folder / f"{name}.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "open", "high", "low", "close", "volume"])
        w.writerows([c.start.isoformat(), c.open, c.high, c.low, c.close, c.volume] for c in candles)


CONFIG = """mode = "paper"
data_dir = "{data}"
[[strategies]]
name = "follower"
class = "tests.test_strategy_replay:FollowerOne"
symbols = ["NSE:ABC"]
[strategies.params]
profile = "intraday"
timeframes = ["5m", "15m"]
"""


def test_the_command_line_replays_any_strategy(tmp_path, market, capsys):
    config = tmp_path / "config.toml"
    config.write_text(CONFIG.format(data=(tmp_path / "data").as_posix()), encoding="utf-8")
    write_csv(tmp_path / "csv", market)
    args = ["replay", "--config", str(config), "--csv-dir", str(tmp_path / "csv"), "--synthetic",
            "--out", str(tmp_path / "out")]
    with pytest.raises((SystemExit, ValueError), match="several timeframes"):
        __main__.main(args)
    __main__.main([*args, "--strategy", "follower", "--timeframe", "15m"])
    run = json.loads((tmp_path / "out" / "run.json").read_text(encoding="utf-8"))
    assert (run["status"], run["strategy"], run["strategy_id"], run["profile"], run["data_label"]) == (
        "completed", "follower", "follower", "intraday", "SYNTHETIC")
    assert run["timeframes"] == {"EXECUTION": "15m"} and run["trades"] > 0
    assert run["signals"] >= run["trades"] and isinstance(run["not_traded"], dict)
    assert "follower" in (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")
    assert "not traded" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        __main__.main([*args, "--strategy", "nope"])


def test_reports_count_each_trade_once():
    """Variants and the SHADOW copy of a paper trade are the same trade again."""
    def row(mode, variant, net=1.0, exit_mode="EXTEND_3R_5R"):
        return {"trade_id": f"{mode}{variant}", "mode": mode, "variant": variant, "symbol": "ABC", "net_pnl": net,
                "gross_pnl": net, "charges": 0.0, "net_r": net, "gross_r": net, "entry_mode": "LIVE_BREAK",
                "exit_mode": exit_mode, "entry_ts": "2026-12-16T10:05:00+05:30", "exit_ts": "2026-12-16T10:15:00+05:30",
                "strategy_id": "MTF", "details": {"filters": {"A": {"passed": True}}}}

    rows = [row("REAL", "V0"), row("SHADOW", "V0"), row("SHADOW", "V1"), row("SHADOW", "X1", -1.0, "FIXED_3R")]
    for name in ("by_strategy", "by_stock", "by_time_window", "market_conditions"):
        assert [(g["group"][0], g["trades"]) for g in reports.build(rows, name)] == [("REAL", 1), ("SHADOW", 1)], name
    assert {g["group"]: g["trades"] for g in reports.build(rows, "by_exit_mode")} == {
        ("REAL", "EXTEND_3R_5R"): 1, ("SHADOW", "EXTEND_3R_5R"): 1, ("SHADOW", "FIXED_3R"): 1}
    assert [g["trades"] for g in reports.build(rows, "by_entry_mode")] == [1, 1]
    passed = [g for g in reports.build(rows, "filter_effectiveness") if g["filter"] == "A" and g["would_pass"]]
    assert [(g["mode"], g["trades"]) for g in passed] == [("REAL", 1), ("SHADOW", 1)]
    assert len(reports.build(rows, "by_variant")) == 4


def test_reports_without_trades_have_headers_and_say_so(tmp_path):
    run = {"candles_checked": 200, "signals": 3, "signal_trades": 0, "not_traded": {"too far from SMA 20": 3},
           "rule_passes": {"5m adx rising": 100, "5m plus di rising": 20}}
    reports.write_all([], tmp_path, run)
    for name in reports.REPORTS:
        lines = (tmp_path / f"{name}.csv").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1 and ("trade" in lines[0]), name
    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "No trades" in text and "| Not traded: too far from SMA 20 | 3 |" in text
    assert text.index("plus di rising | 10%") < text.index("adx rising | 50%")  # strictest first
    assert "From signals" not in reports.summary_markdown([])  # the live journal has no such counts


def test_an_adx_replay_accounts_for_every_signal(tmp_path, market, capsys):
    config = tmp_path / "config.toml"
    small = "[strategies.params.indicators]\nmin_candles_2m = 220\nmin_candles_5m = 60\nmin_candles_15m = 30\n"
    config.write_text(f'mode = "paper"\ndata_dir = "{(tmp_path / "data").as_posix()}"\n' + MTF + small, encoding="utf-8")
    write_csv(tmp_path / "csv", market)
    out = tmp_path / "out"
    __main__.main(["replay", "--config", str(config), "--csv-dir", str(tmp_path / "csv"), "--synthetic", "--out", str(out)])
    run = json.loads((out / "run.json").read_text(encoding="utf-8"))
    db = StrategyDB(out / "replay.sqlite", "replay")
    v0 = db.query("SELECT COUNT(*) AS n FROM trades WHERE variant='V0'")[0]["n"]
    db.close()
    assert run["signal_trades"] == v0 <= run["trades"]
    assert run["candles_checked"] > run["signals"] > 0
    assert run["signals"] == v0 + sum(run["not_traded"].values())
    assert len(run["rule_passes"]) == 8 and min(run["rule_passes"].values()) >= run["signals"]
    assert "red candles in entry hours" in capsys.readouterr().out
    assert "Passed all trend rules" in (out / "summary.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- dashboard
MTF = """[[strategies]]
name = "mtf"
class = "algotrade.strategies.mtf_adx:MtfAdxPullbackStrategy"
[strategies.params]
profile = "scalping"
watchlist = [{ symbol = "NSE:INFY" }]
"""


@pytest.fixture
def dash(tmp_path):
    head, rest = CONFIG.format(data=(tmp_path / "data").as_posix()).split("[[strategies]]")
    path = tmp_path / "config.toml"
    path.write_text(head + MTF + "[[strategies]]" + rest, encoding="utf-8")
    cfg = load_config(path)
    d = build_dashboard(OfflineApp(cfg), cfg, str(path), trading=False, port=0)
    yield d
    d.jobs.stop()


def test_the_dashboard_lists_every_strategy(dash):
    c = dash.config()
    mtf, mine = c["strategies"]
    assert (mtf["id"], mtf["has_variants"], mtf["single_timeframe"]) == ("MTF_ADX_PULLBACK", True, False)
    assert (mine["id"], mine["has_variants"], mine["profiles"]) == ("follower", False, ["intraday"])
    assert mine["choices"]["intraday"] == [{"EXECUTION": "5m"}, {"EXECUTION": "15m"}]
    assert mine["choices"]["long-term"], "every profile has a choice, even if a timeframe doesn't fit it"
    assert c["watchlist"] == ["NSE:INFY", "NSE:ABC"] and c["active_profiles"] == ["scalping", "intraday"]


def test_the_dashboard_works_without_the_adx_strategy(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG.format(data=(tmp_path / "data").as_posix()), encoding="utf-8")
    cfg = load_config(path)
    c = build_dashboard(OfflineApp(cfg), cfg, str(path), trading=False, port=0).config()
    assert [s["name"] for s in c["strategies"]] == ["follower"]
    assert c["variants"] == [] and all(p["entry_rules"] is None for p in c["profiles"])
    json.dumps(c, default=str)


def test_replay_jobs_check_the_strategy_and_timeframe(dash, tmp_path):
    write_csv(tmp_path / "csv", bars())
    ask = {"source": "csv", "csv_dir": str(tmp_path / "csv"), "strategy": "follower"}
    args, meta = dash.jobs._parse({**ask, "timeframe": "15m", "variants": ["V0"]})
    assert {"--strategy=follower", "--timeframe=15m", "--profile=intraday"} <= set(args)
    assert meta["strategy"] == "follower" and not any(a.startswith("--variants") for a in args)
    for bad, why in (({}, "several timeframes"), ({"strategy": "nope"}, "strategy must be"),
                     ({"timeframe": 15}, "must be text"), ({"timeframe": "7m"}, "Kite has no"),
                     ({"timeframe": "15m", "variants": ["V1"]}, "no shadow variants"),
                     ({"timeframe": "--oos=1"}, "timeframe")):
        with pytest.raises(ValueError, match=why):
            dash.jobs._parse({**ask, **bad})
    assert "--strategy=mtf" in dash.jobs._parse({"source": "csv", "csv_dir": ask["csv_dir"]})[0]


def test_a_dashboard_replay_of_any_strategy(dash, tmp_path, market):
    write_csv(tmp_path / "csv", market)
    run = dash.jobs.start({"source": "csv", "csv_dir": str(tmp_path / "csv"), "synthetic": True,
                           "strategy": "follower", "timeframe": "15m"})
    deadline = time.monotonic() + 90
    while dash.jobs.running() and time.monotonic() < deadline:
        time.sleep(0.2)
    out = dash.replay(run["id"])
    assert out["status"] == "completed", out.get("error")
    assert out["strategy"] == "follower" and out["signals"] >= out["trades"] > 0
    assert {v["variant"] for v in out["by_variant"]} == {"V0"}
    assert dash.performance({"run": run["id"]})["by_strategy"]
    assert dash.trade_page({"run": run["id"], "strategy": "follower"})["total"] == out["trades"]
    assert dash.trade_page({"run": run["id"], "strategy": "MTF_ADX_PULLBACK"})["total"] == 0
