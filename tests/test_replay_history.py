"""Which history is fetched for each profile, and what replay does with it:
native intervals, request limits, warm-up, square-off and overnight holding.
All data is synthetic."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from algotrade.clock import IST
from algotrade.config import ChargesConfig
from algotrade.execution.charges import round_trip_charges
from algotrade.marketdata.candles import resample
from algotrade.marketdata.kite_feed import KITE_INTERVAL, MAX_DAYS, HistoricalLoader, history_days
from algotrade.models import Candle, Side
from algotrade.replay import check_replayable, fetch_kite_history, run_replay
from algotrade.strategies.mtf_adx.executors import EntryRequest, VirtualBook
from algotrade.strategies.mtf_adx.params import VariantConfig, parse_params
from algotrade.timeframes import DEFAULT_PROFILES, Timeframe, TradingProfile, parse_profile

from .conftest import RELIANCE, ist
from .mtf_fixtures import TOK, FakeView, make_setup, shadow_runner
from .strategy_fixtures import minute_candles, trading_days

LAST = date(2026, 12, 15)
NOW = datetime(2026, 12, 16, 8, 0, tzinfo=IST)
SMALL = {"indicators": {"min_candles_2m": 220, "min_candles_5m": 60, "min_candles_15m": 30}}


class FakeKite:
    """Serves every interval from the same 1-minute candles and enforces Kite's limits."""

    def __init__(self, minutes: list[Candle], by_interval: dict | None = None):
        self.minutes = minutes
        self.calls: list[tuple[str, datetime, datetime]] = []
        self.by_interval = {} if by_interval is None else by_interval  # resampled once per module

    def _candles(self, interval: str) -> list[Candle]:
        if interval not in self.by_interval:
            tf = next(m for m, name in KITE_INTERVAL.items() if name == interval)
            self.by_interval[interval] = self.minutes if tf == 1 else resample(self.minutes, tf)
        return self.by_interval[interval]

    def historical_data(self, token, start, end, interval):
        self.calls.append((interval, start, end))
        tf = next(m for m, name in KITE_INTERVAL.items() if name == interval)
        assert end - start <= timedelta(days=MAX_DAYS[tf]), f"{interval} request is too long"
        return [{"date": c.start, "open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume}
                for c in self._candles(interval) if start <= c.start <= end]


@pytest.fixture(scope="module")
def minutes():
    return minute_candles(1, trading_days(LAST + timedelta(days=1), 60), seed=19, drift=0.03)


@pytest.fixture(scope="module")
def resampled():
    return {}


@pytest.fixture
def kite(minutes, resampled):
    return FakeKite(minutes, resampled)


def key(r):
    return r["variant"], r["entry_ts"], r["exit_ts"], r["entry_price"], r["exit_price"], r["exit_reason"]


# ----------------------------------------------------------------- fetching
def test_request_limits_match_kite():
    assert {KITE_INTERVAL[tf]: d for tf, d in MAX_DAYS.items()} == {
        "minute": 60, "2minute": 60, "3minute": 100, "4minute": 100, "5minute": 100, "10minute": 100,
        "15minute": 200, "30minute": 200, "60minute": 400, "2hour": 400, "3hour": 400, "4hour": 400,
        "day": 2000, "week": 2000}


@pytest.mark.parametrize("tf", [2, 30, 1440])
def test_loader_asks_for_the_interval_itself(kite, tf):
    got = HistoricalLoader(kite, 0).load(RELIANCE, tf, NOW, 20)
    assert {c[0] for c in kite.calls} == {KITE_INTERVAL[tf]}
    assert got and all(c.timeframe == tf and c.complete for c in got)


def test_long_ranges_are_split_without_losing_or_repeating_candles(kite, minutes):
    start = minutes[0].start
    got = HistoricalLoader(kite, 0).load_range(RELIANCE, 1, start, NOW, NOW)
    assert len(kite.calls) == 2  # more than 60 days of 1-minute data
    assert [c.start for c in got] == [c.start for c in minutes]


def test_unfinished_candles_are_dropped(kite):
    now = datetime(2026, 12, 15, 10, 20, tzinfo=IST)
    loader = HistoricalLoader(kite, 0)
    assert loader.load(RELIANCE, 60, now, 3)[-1].start == ist(9, 15, day=LAST)
    assert loader.load(RELIANCE, 1440, now, 5)[-1].start.date() == date(2026, 12, 14)
    # the last hourly candle of a day is final at the close, not an hour after it starts
    closed = datetime(2026, 12, 15, 15, 31, tzinfo=IST)
    assert loader.load(RELIANCE, 60, closed, 3)[-1].start == ist(15, 15, day=LAST)


def test_weekly_requests_start_on_monday():
    kite = FakeKite([])
    kite.by_interval["week"] = []
    HistoricalLoader(kite, 0).load_range(RELIANCE, 10080, datetime(2018, 1, 3, tzinfo=IST), NOW, NOW)
    assert len(kite.calls) == 2 and all(start.weekday() == 0 for _, start, _ in kite.calls)


def test_unsupported_interval_is_refused():
    with pytest.raises(ValueError, match="no 7-minute"):
        HistoricalLoader(FakeKite([]), 0).load(RELIANCE, 7, NOW, 10)


@pytest.mark.parametrize("tf,need", [(2, 250), (5, 250), (15, 250), (15, 60), (60, 100), (1440, 60)])
def test_history_days_cover_the_indicator_minimum(tf, need):
    per_session = -(-375 // tf) if tf < 1440 else 1
    weekdays = sum((NOW.date() - timedelta(days=i)).weekday() < 5 for i in range(1, history_days(tf, need)))
    holidays = weekdays // 16 + 1  # NSE has about 15 a year
    assert (weekdays - holidays) * per_session >= need


@pytest.mark.parametrize("name,intervals", [
    ("scalping", {"minute", "5minute", "15minute"}),
    ("intraday", {"5minute", "15minute", "60minute"}),
    ("swing", {"15minute", "60minute", "day"}),
])
def test_each_profile_fetches_its_own_timeframes(kite, name, intervals):
    first = date(2026, 12, 8)
    p = parse_params({})
    bars, native = fetch_kite_history(kite, {"RELIANCE": RELIANCE}, first, LAST, name, p, NOW, min_interval_s=0)
    assert {c[0] for c in kite.calls} == intervals
    assert bars["RELIANCE"][-1].start.date() == LAST  # the end date is included
    for tf, candles in native["RELIANCE"].items():
        assert min(c[1] for c in kite.calls if c[0] == KITE_INTERVAL[tf]).date() < first  # warm-up history
        assert candles and {c.timeframe for c in candles} == {tf}


def test_profiles_replay_cannot_run_are_refused():
    for profile in DEFAULT_PROFILES.values():
        check_replayable(profile)
    odd = TradingProfile("odd", Timeframe("60m"), Timeframe("15m"), Timeframe("7m"))
    with pytest.raises(ValueError, match="no 7m history for EXECUTION"):
        check_replayable(odd)


# ------------------------------------------------------------------- replay
def test_native_and_built_candles_give_the_same_trades(kite):
    p = parse_params(SMALL)
    first = date(2026, 12, 1)
    bars, native = fetch_kite_history(kite, {"AAA": RELIANCE}, first, LAST, "scalping", p, NOW, min_interval_s=0)
    with_native = run_replay(bars, p, native=native, trade_from=first)
    built = run_replay(bars, p, trade_from=first)
    assert with_native.trades and [key(r) for r in with_native.trades] == [key(r) for r in built.trades]
    assert with_native.days[0] == first and all(r["trading_date"] >= "2026-12-01" for r in with_native.trades)


def test_bars_that_straddle_a_timeframe_are_refused(minutes):
    """2-minute bars can't build 5m/15m candles (09:19-09:21 crosses 09:20)."""
    two = [c for c in resample(minutes, 2) if c.complete]
    with pytest.raises(ValueError, match="cannot be built from 2-minute bars"):
        run_replay({"AAA": two}, parse_params(SMALL))


def replay_profile(kite, name):
    p = parse_params({"indicators": {"min_candles_2m": 220, "min_candles_5m": 60, "min_candles_15m": 28}})
    first = date(2026, 11, 2)
    bars, native = fetch_kite_history(kite, {"AAA": RELIANCE}, first, LAST, name, p, NOW, min_interval_s=0)
    return run_replay(bars, p, [], native=native, trade_from=first, profile=name).trades


def test_intraday_trades_the_live_break_on_5m_bars_and_is_flat_every_day(kite):
    """With execution-sized bars the live-break entry used to be impossible."""
    trades = replay_profile(kite, "intraday")
    assert any(r["entry_mode"] == "LIVE_BREAK" for r in trades)
    assert all(r["entry_ts"][:10] == r["exit_ts"][:10] and r["exit_ts"][11:16] <= "15:10" for r in trades)


def test_swing_holds_overnight_and_pays_delivery_charges():
    minutes = minute_candles(1, trading_days(LAST + timedelta(days=1), 60), seed=13, drift=0.03)
    trades = replay_profile(FakeKite(minutes), "swing")
    assert trades and not any(r["exit_reason"] == "SQUARE_OFF" for r in trades)
    held = [r for r in trades if r["entry_ts"][:10] != r["exit_ts"][:10]]
    assert held and len(held) < len(trades)
    for r in trades:
        want = round_trip_charges(RELIANCE, Side.BUY, r["qty"], r["entry_price"], r["exit_price"], ChargesConfig(),
                                  delivery=r in held).total
        assert r["charges"] == pytest.approx(want, abs=1e-3)


def test_square_off_uses_the_last_price_not_the_entry_price(minutes):
    recent = minutes[-375 * 25:]
    p = parse_params(SMALL)
    long = next(r for r in run_replay({"AAA": recent}, p, []).trades if r["duration_s"] >= 240)
    at = datetime.fromisoformat(long["entry_ts"]) + timedelta(minutes=3)
    cut = next(r for r in run_replay({"AAA": recent}, p, [], square_off=at.time()).trades
               if r["entry_ts"] == long["entry_ts"])
    last = next(c.close for c in recent if c.end == at)
    assert (cut["exit_reason"], cut["exit_ts"]) == ("SQUARE_OFF", at.isoformat())
    assert cut["exit_price"] == pytest.approx(last - 0.05, abs=0.051) and last != cut["entry_price"]


def test_trade_still_open_when_the_data_ends_is_reported(minutes):
    recent = minutes[-375 * 25:]
    p = parse_params(SMALL)
    long = next(r for r in run_replay({"AAA": recent}, p, []).trades if r["duration_s"] >= 240)
    at = datetime.fromisoformat(long["entry_ts"]) + timedelta(minutes=3)
    last = run_replay({"AAA": [c for c in recent if c.end <= at]}, p, []).trades[-1]
    assert (last["entry_ts"], last["exit_ts"], last["exit_reason"]) == (
        long["entry_ts"], at.isoformat(), "END_OF_DATA")


def test_expired_retest_limit_does_not_fill_in_a_longer_bar():
    """The 240 s limit order is already dead when the next 5-minute bar starts."""
    v, r = FakeView(), shadow_runner(VariantConfig("E2", entry_mode="CONFIRM_AND_RETEST"))
    filled = []
    r.exec.submit(EntryRequest(TOK, RELIANCE, Side.BUY, 1, 99.0, 5, 100.0, 100.5, ist(10, 0), ist(10, 0),
                               limit_price=100.0, timeout_s=240))
    make_setup(r, v)
    r.st(TOK).phase = "ENTRY_PENDING"
    r.exec.on_closed = lambda t, i: (filled.append(i.filled), setattr(r.st(t), "phase", "IDLE"))
    v.set_now(ist(10, 5))
    r.on_bar(TOK, Candle(TOK, 5, ist(10, 5), 100.2, 101.0, 99.5, 100.4, 100, True), 100.3, v)
    assert filled == [False] and TOK not in r.exec.pos


def test_same_day_profile_is_flat_even_if_the_bars_stop_early(minutes):
    cut = [c for c in minutes[-375 * 25:] if c.start.strftime("%H:%M") < "13:00"]
    res = run_replay({"AAA": cut}, parse_params(SMALL), [])
    assert res.trades and all(r["entry_ts"][:10] == r["signal_ts"][:10] for r in res.trades)
    days = sorted({c.start.date().isoformat() for c in cut})
    for r in res.trades:  # closed that day, or at the very next bar that exists
        assert days.index(r["exit_ts"][:10]) - days.index(r["entry_ts"][:10]) <= 1
        if r["exit_ts"][:10] != r["entry_ts"][:10]:
            assert r["exit_reason"] == "SQUARE_OFF" and r["exit_ts"][11:16] == "09:15"


# ---------------------------------------------------------- overnight rules
@pytest.mark.parametrize("name", ["scalping", "intraday"])
def test_same_day_profiles_cannot_be_configured_to_hold_overnight(name):
    with pytest.raises(ValueError, match="squared off the same day"):
        parse_profile({"name": name, "overnight": True, "mandatory_square_off": False})
    with pytest.raises(ValueError, match="squared off the same day"):
        parse_profile({"name": name, "mandatory_square_off": False})


def test_swing_and_long_term_hold_overnight_but_not_live():
    for name in ("swing", "long-term"):
        p = DEFAULT_PROFILES[name]
        assert p.overnight and not p.mandatory_square_off and not p.live_enabled
        with pytest.raises(ValueError, match="live execution"):
            parse_profile({"name": name, "live_enabled": True})


def test_delivery_charges_apply_only_to_positions_held_overnight():
    cfg = ChargesConfig()
    c = round_trip_charges(RELIANCE, Side.BUY, 10, 1000.0, 1100.0, cfg, delivery=True)
    assert c.brokerage == 0 and c.dp == 15.34
    assert c.stt == pytest.approx(21.0) and c.stamp == pytest.approx(1.5)
    assert c.total == pytest.approx(c.stt + c.stamp + c.txn + c.sebi + c.gst + c.dp)

    def charged(exit_at):
        closed = []
        book = VirtualBook(cfg, 0, on_closed=lambda t, i: closed.append(i))
        book.submit(EntryRequest(1, RELIANCE, Side.BUY, 10, 990.0, 5, 1000.0, 1000.0, ist(10, 0), ist(10, 0)))
        book.exit(1, "X", 1100.0, now=exit_at)
        return closed[0].charges

    assert charged(ist(14, 0)) == pytest.approx(
        round_trip_charges(RELIANCE, Side.BUY, 10, 1000.0, 1100.0, cfg).total, abs=1e-3)
    assert charged(ist(9, 30, day=date(2026, 12, 17))) == pytest.approx(c.total, abs=1e-3)
