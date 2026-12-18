"""Traffic Light. Hand-made or synthetic prices only; nothing here says anything about profit.

The standard pair: 09:40 green, 09:41 red, range 98 to 102. It breaks at 102.05 or 97.95."""

from __future__ import annotations

import json
from datetime import date

import pytest

from algotrade.journal import StrategyDB
from algotrade.models import Candle, Instrument, InstrumentType
from algotrade.strategies.traffic_light import TrafficLightParams, TrafficLightStrategy, _Chart
from algotrade.strategy.engine import load_strategy_class
from algotrade.strategy.instances import instances, replay_instance
from algotrade.strategy_replay import run_strategy_replay
from algotrade.timeframes import DEFAULT_PROFILES

from .conftest import ist, make_cfg
from .strategy_fixtures import minute_candles, trading_days
from .test_strategy_replay import OTHER, STOCK, THU, WED, bars, hhmm

INDEX = Instrument(9, "NIFTY 50", "NSE", InstrumentType.INDEX, 1, 0.05)
GREEN, RED = (100, 102, 99, 101), (101, 101.5, 98, 99)
PAIR = {"09:40": GREEN, "09:41": RED}
BREAK = {"09:50": (99, 103, 99, 103)}


def replay(data, timeframe="1m", profile="scalping", slip=0, inst=STOCK, index_points=False, **params):
    entry = {"name": "traffic_light", "params": params}
    i = replay_instance(entry, TrafficLightStrategy, DEFAULT_PROFILES, profile, timeframe)
    db = StrategyDB(":memory:", "replay")
    res = run_strategy_replay(TrafficLightStrategy, i, "traffic-light", make_cfg(paper={"slippage_ticks": slip}),
                              {"ABC": inst, "XYZ": OTHER}, data if isinstance(data, dict) else {"ABC": data}, db=db,
                              trade_from=min(c.start.date() for c in data), index_points=index_points)
    res.setups = [{**r, "reasons": json.loads(r["reasons"]), "details": json.loads(r["details"])}
                  for r in db.query("SELECT * FROM setups ORDER BY setup_start")]
    return res


def one(res):
    assert len(res.trades) == 1, (res.trades, res.setups)
    return res.trades[0]


def outcomes(res):
    return [(hhmm(s["setup_start"]), s["outcome"], *s["reasons"]) for s in res.setups]


def events(setup):
    return [e["event"] for e in setup["details"]["events"]]


# ------------------------------------------------------------------ the setup
@pytest.mark.parametrize("first,second,pair", [
    ((100, 102, 99, 101), (101, 101.5, 98, 99), "green-red"),
    ((101, 101.5, 98, 99), (99, 102, 98.5, 101), "red-green")])
def test_two_candles_of_opposite_colour_make_a_setup(first, second, pair):
    res = replay(bars({"09:40": first, "09:41": second}))
    s = res.setups[0]["details"]
    assert (s["pair"], s["range_high"], s["range_low"], s["range"]) == (pair, 102, 98, 4)
    assert (s["buy_above"], s["sell_below"], s["timeframe"]) == (102.05, 97.95, "1m")
    assert outcomes(res) == [("09:42", "SETUP_EXPIRED", "ENTRY_WINDOW_CLOSED")], "known only when the second candle ends"


@pytest.mark.parametrize("first,second", [
    ((100, 102, 99, 101), (101, 103, 100, 102)),   # both green
    ((101, 102, 98, 100), (100, 101, 97, 99)),     # both red
    ((100, 102, 99, 101), (101, 102, 98, 101))])   # the second is a doji
def test_other_pairs_are_not_a_setup(first, second):
    assert replay(bars({"09:40": first, "09:41": second})).setups == []


def test_a_missing_candle_breaks_the_pair():
    data = [b for b in bars({"09:40": GREEN, "09:42": RED}) if f"{b.start:%H:%M}" != "09:41"]
    assert replay(data).setups == []


@pytest.mark.parametrize("tick,high,low,up,down", [
    (0.05, 102, 98, 102.05, 97.95), (0.05, 102.03, 97.97, 102.05, 97.95), (0.1, 1300.3, 1290.7, 1300.4, 1290.6),
    (1, 10, 9, 11, 8), (0.01, 33.33, 33.1, 33.34, 33.09)])
def test_the_first_tradable_price_beyond_the_range(tick, high, low, up, down):
    strategy = TrafficLightStrategy("x", [7], {"profile": "scalping", "timeframe": "1m"})
    c = Candle(7, 1, ist(9, 40), low, high, low, high, 1, True)
    s = strategy._setup(_Chart(Instrument(7, "A", "NSE", InstrumentType.EQ, 1, tick), 1, ist(9, 15)), c, c)
    assert (s.up, s.down) == (pytest.approx(up), pytest.approx(down))


# ----------------------------------------------------------- entry, stop, target
def test_a_long_breakout_fills_at_the_level_with_slippage_and_measures_risk_from_the_fill():
    t = one(replay(bars({**PAIR, **BREAK, "10:00": (103, 112, 103, 112)}), slip=1))
    assert (t["direction"], t["theoretical_entry"], t["entry_price"], hhmm(t["entry_ts"])) == ("BUY", 102.05, 102.1, "09:50")
    assert (t["initial_stop"], t["initial_risk"], t["exit_reason"], t["ambiguous"]) == (98, 4.1, "TARGET", 0)
    assert t["exit_price"] == pytest.approx(110.25), "target 102.1 + 2 x 4.1, sold one tick below"


def test_a_short_breakout():
    t = one(replay(bars({**PAIR, "09:50": (99, 99, 97, 97), "10:00": (97, 97, 80, 80)})))
    assert (t["direction"], t["entry_price"], t["initial_stop"]) == ("SELL", 97.95, 102)
    assert t["exit_price"] == pytest.approx(89.85) and t["gross_r"] == pytest.approx(2)


@pytest.mark.parametrize("rr", [1, 1.5, 2, 3, 4])
def test_the_target_is_a_multiple_of_the_risk(rr):
    t = one(replay(bars({**PAIR, **BREAK, "10:00": (103, 130, 103, 130)}), risk_reward_ratio=rr))
    assert t["exit_price"] == pytest.approx(102.05 + rr * 4.05, abs=0.051) and t["exit_reason"] == "TARGET"


def test_the_stop_is_the_other_end_of_the_range():
    res = replay(bars({**PAIR, **BREAK, "10:00": (103, 103, 97, 97)}))
    t = one(res)
    assert (t["exit_price"], t["exit_reason"], t["gross_r"], t["ambiguous"]) == (98, "STOP_LOSS", -1, 0)
    assert events(res.setups[0]) == ["SETUP_DETECTED", "BREAKOUT_DETECTED", "ENTRY_TRIGGERED", "STOP_LOSS_HIT",
                                     "DAILY_LIMIT_REACHED"]


def test_touching_the_range_is_not_a_break():
    assert replay(bars({**PAIR, "09:50": (99, 102, 98, 99)})).trades == []


def test_a_buffer_moves_the_trigger_and_not_the_stop():
    data = bars({**PAIR, "09:50": (99, 102.5, 99, 102), "10:00": (102, 104, 102, 104)})
    t = one(replay(data, breakout_buffer={"points": 1}))
    assert (hhmm(t["entry_ts"]), t["entry_price"], t["initial_stop"]) == ("10:00", 103.05, 98)


def test_a_gap_over_the_trigger_fills_at_the_open():
    t = one(replay(bars({**PAIR, "09:50": (105, 106, 104, 105), "10:00": (105, 120, 105, 120)})))
    assert (t["entry_price"], t["initial_risk"], t["exit_price"]) == (105, 7, 119)


def test_a_gap_over_the_stop_fills_at_the_open():
    t = one(replay(bars({**PAIR, **BREAK, "10:00": (95, 96, 94, 95)})))
    assert (t["exit_price"], t["exit_reason"]) == (95, "STOP_LOSS") and t["gross_r"] < -1


@pytest.mark.parametrize("open_,side,entry,exit_", [(99, "SELL", 97.95, 102), (101, "BUY", 102.05, 98)])
def test_a_bar_that_breaks_both_ways_is_a_marked_loss(open_, side, entry, exit_):
    t = one(replay(bars({**PAIR, "09:50": (open_, 120, 80, 100)})))
    assert (t["direction"], t["entry_price"], t["exit_price"], t["ambiguous"]) == (side, entry, exit_, 1)
    assert t["exit_reason"] == "STOP_LOSS", "never the target, although the bar reached it"


def test_stop_and_target_in_one_later_bar_is_a_marked_loss():
    t = one(replay(bars({**PAIR, **BREAK, "10:00": (103, 120, 90, 103)})))
    assert (t["exit_price"], t["exit_reason"], t["ambiguous"]) == (98, "STOP_LOSS", 1)


def test_the_low_of_the_entry_bar_counts_against_the_trade():
    t = one(replay(bars({**PAIR, "09:50": (99, 103, 98, 103)})))
    assert (t["entry_price"], t["exit_price"], t["ambiguous"]) == (102.05, 98, 1)


def test_the_target_can_be_reached_in_the_entry_bar():
    t = one(replay(bars({**PAIR, "09:50": (99, 120, 99, 120)})))
    assert t["exit_reason"] == "TARGET" and t["ambiguous"] == 0


# ------------------------------------------------------------- candle close mode
def test_candle_close_mode_waits_for_a_close_beyond_the_range():
    data = bars({**PAIR, "09:50": (99, 104, 99, 101), "09:55": (101, 103, 101, 103), "09:56": (103.5, 104, 103, 104)})
    t = one(replay(data, breakout_confirmation="candle_close"))
    assert (hhmm(t["entry_ts"]), t["entry_price"], t["theoretical_entry"]) == ("09:56", 103.5, 103)


def test_a_three_role_setup_confirms_on_the_execution_candle():
    data = bars({"09:40": GREEN, "09:45": RED, "09:52": (99, 103, 99, 103), "09:53": (103, 104, 103, 104)})
    t = one(replay(data, timeframe=None, profile="intraday", setup_timeframe="5m", execution_timeframe="1m",
                   breakout_confirmation="candle_close"))
    assert hhmm(t["entry_ts"]) == "09:53" and t["details"]["timeframes"] == {"PULLBACK": "5m", "EXECUTION": "1m"}


# ---------------------------------------------------------------- opening candle
@pytest.mark.parametrize("ignore,found", [("auto", 0), (True, 0), (False, 1)])
def test_the_opening_one_minute_candle(ignore, found):
    assert len(replay(bars({"09:15": GREEN, "09:16": RED}), ignore_opening_candle=ignore).setups) == found


@pytest.mark.parametrize("ignore,found", [("auto", 1), (False, 1), (True, 0)])
def test_the_opening_five_minute_candle(ignore, found):
    res = replay(bars({"09:15": GREEN, "09:20": RED}), timeframe="5m", ignore_opening_candle=ignore)
    assert len(res.setups) == found


# ------------------------------------------------------------------------ limits
@pytest.mark.parametrize("params,reason", [
    ({"maximum_range": {"points": 3}}, "RANGE_TOO_LARGE"), ({"maximum_range": {"percent": 3}}, "RANGE_TOO_LARGE"),
    ({"maximum_range": {"money": 30}, "quantity": 10}, "RANGE_TOO_LARGE"),
    ({"maximum_range": {"atr": 2}}, "RANGE_TOO_LARGE"), ({"minimum_range": {"points": 5}}, "RANGE_TOO_SMALL"),
    ({"maximum_range": {"points": 100}, "per_symbol": {"NSE:ABC": {"maximum_range": {"points": 3}}}}, "RANGE_TOO_LARGE")])
def test_a_range_outside_the_limits_is_rejected(params, reason):
    res = replay(bars({**PAIR, **BREAK}), **params)
    assert outcomes(res) == [("09:42", "SETUP_REJECTED", reason)] and not res.trades


@pytest.mark.parametrize("params", [{"maximum_range": {"points": 4}}, {"minimum_range": {"points": 4}},
                                    {"maximum_range": {"money": 40}, "quantity": 10}])
def test_a_range_at_the_limit_is_allowed(params):
    assert one(replay(bars({**PAIR, **BREAK}), **params))


def test_the_stop_distance_is_measured_from_the_price_after_a_gap():
    limit = {"maximum_stop_loss": {"points": 5}}
    assert one(replay(bars({**PAIR, **BREAK}), **limit))
    res = replay(bars({**PAIR, "09:50": (105, 106, 104, 105)}), **limit)
    assert outcomes(res) == [("09:42", "ENTRY_REJECTED", "STOP_TOO_FAR")]


# -------------------------------------------------------- one setup, one decision
SECOND = {"09:43": (99, 99.5, 98.5, 99.2), "09:44": (99.2, 99.4, 98.8, 99)}  # a smaller pair inside the first


def test_the_first_setup_is_kept_by_default():
    res = replay(bars({**PAIR, **SECOND, **BREAK}))
    assert one(res)["entry_price"] == 102.05 and len(res.setups) == 1


def test_a_newer_setup_can_replace_the_waiting_one():
    res = replay(bars({**PAIR, **SECOND, **BREAK}), setup_replacement_policy="replace")
    assert one(res)["entry_price"] == 99.55
    assert outcomes(res)[0] == ("09:42", "SETUP_REPLACED", "NEWER_PAIR") and outcomes(res)[1][0] == "09:45"


def test_a_setup_expires():
    data = {**PAIR, "09:45": (99, 103, 99, 103)}  # the fourth candle after the pair
    assert one(replay(bars(data), setup_expiry_candles=4))
    res = replay(bars(data), setup_expiry_candles=3)
    assert outcomes(res)[0] == ("09:42", "SETUP_EXPIRED", "NOT_BROKEN_IN_3_CANDLES") and not res.trades


def test_one_setup_gives_one_trade():
    again = {"09:55": (103, 103, 97, 97), "10:00": (97, 103, 97, 97)}  # back above the range and down again
    res = replay(bars({**PAIR, **BREAK, **again}), max_trades_per_day=0)
    assert [hhmm(t["entry_ts"]) for t in res.trades] == ["09:50"]


def test_a_break_before_the_entry_window_uses_the_setup_up():
    res = replay(bars({"09:20": GREEN, "09:21": RED, "09:25": (99, 103, 99, 103), "09:35": (103, 104, 103, 103)}))
    assert outcomes(res)[0] == ("09:22", "ENTRY_REJECTED", "OUTSIDE_ENTRY_WINDOW") and not res.trades


def test_an_afternoon_session():
    later = {"13:04": (99, 100, 99, 100), "13:05": GREEN, "13:06": RED, "13:10": (99, 103, 99, 103)}
    res = replay(bars({**PAIR, **later}), setup_start_time="13:05", entry_start_time="13:05", entry_end_time="14:30")
    assert hhmm(one(res)["entry_ts"]) == "13:10" and len(res.setups) == 1


def test_a_waiting_setup_does_not_survive_the_day():
    res = replay(bars({"14:40": GREEN, "14:41": RED}) + bars({"09:35": (99, 110, 99, 99)}, day=THU, price=99))
    assert not res.trades and outcomes(res)[0] == ("14:42", "SETUP_EXPIRED", "ENTRY_WINDOW_CLOSED")


def test_square_off_is_a_session_exit():
    res = replay(bars({**PAIR, **BREAK}))
    assert one(res)["exit_reason"] == "SQUARE_OFF" and hhmm(one(res)["exit_ts"]) == "15:10"
    assert res.setups[0]["outcome"] == "SESSION_EXIT"


def test_a_swing_short_is_refused_and_a_long_is_held_overnight():
    short = replay(bars({**PAIR, "09:50": (99, 99, 97, 97)}), profile="swing", timeframe="1m")
    assert short.setups[0]["reasons"] == ["only bought shares can be held overnight"] and not short.trades
    t = one(replay(bars({**PAIR, **BREAK}) + bars({"10:00": (103, 112, 103, 112)}, day=THU, price=103), profile="swing"))
    assert t["exit_reason"] == "TARGET" and t["exit_ts"][:10] == THU.isoformat()


# ------------------------------------------------------------------- daily limits
def losers(n, start=40):
    """``n`` pairs, each broken upwards and stopped out."""
    out, names = {}, []
    for m in range(start, start + n * 10, 10):
        def at(k):
            return f"{9 + (m + k) // 60:02d}:{(m + k) % 60:02d}"
        out |= {at(0): (100, 102, 99, 101), at(1): (101, 101.5, 98, 99), at(3): (99, 103, 99, 103),
                at(5): (103, 103, 97, 97), at(7): (100, 100, 100, 100)}
        names.append(at(3))
    return out, names


def test_the_number_of_trades_a_day():
    data, names = losers(4)
    for limit in (1, 2):
        res = replay(bars(data), max_trades_per_day=limit)
        assert [hhmm(t["entry_ts"]) for t in res.trades] == names[:limit]
    assert events(res.setups[-1])[-1] == "DAILY_LIMIT_REACHED"


def test_three_stop_losses_in_a_row_lock_the_day_and_the_next_day_is_free():
    data, names = losers(5)
    res = replay(bars(data) + bars(data, day=THU), max_trades_per_day=0)
    assert [hhmm(t["entry_ts"]) for t in res.trades] == names[:3] * 2
    assert res.setups[2]["details"]["events"][-1]["reason"] == "3_LOSSES_IN_A_ROW"


def test_a_win_resets_the_row_but_not_the_total():
    data, _ = losers(5)
    data["09:55"] = (103, 120, 103, 120)  # the second trade wins
    assert len(replay(bars(data), max_trades_per_day=0).trades) == 5
    assert len(replay(bars(data), max_trades_per_day=0, max_losses_per_day=2).trades) == 3


def test_the_daily_loss_in_rupees():
    data, _ = losers(4)
    assert len(replay(bars(data), max_trades_per_day=0, quantity=10, max_daily_loss=50).trades) == 2


# ------------------------------------------------------------ switching timeframe
def test_the_fallback_switches_to_five_minute_setups_after_two_trades():
    data, _ = losers(2)
    data |= {"10:15": GREEN, "10:20": RED, "10:30": (99, 104, 99, 104)}

    def used(res):
        return [t["details"]["signal"]["setup_facts"]["timeframe"] for t in res.trades]

    assert set(used(replay(bars(data), max_trades_per_day=0))) == {"1m"}
    res = replay(bars(data), max_trades_per_day=0, timeframe_fallback_enabled=True, fallback_after_trades=2)
    assert used(res) == ["1m", "1m", "5m"] and hhmm(res.trades[2]["entry_ts"]) == "10:30"
    assert "TIMEFRAME_SWITCHED" in events(res.setups[1])
    assert hhmm(res.setups[2]["setup_start"]) == "10:00", "the first five-minute pair completed after the switch"


# ------------------------------------------------------- timeframes and no look-ahead
def timeframes(profile, timeframe=None, **params):
    i = replay_instance({"name": "t", "params": params}, TrafficLightStrategy, DEFAULT_PROFILES, profile, timeframe)
    return {r: str(tf) for r, tf in i.timeframes.items()}


def test_candles_for_each_role():
    assert timeframes("intraday", "5m") == {"PULLBACK": "5m", "EXECUTION": "5m"}
    assert timeframes("intraday") == {"PULLBACK": "15m", "EXECUTION": "5m"}
    assert timeframes("scalping") == {"PULLBACK": "5m", "EXECUTION": "5m"}, "2m doesn't fit into 5m"
    assert timeframes("intraday", setup_timeframe="5m", execution_timeframe="1m", trend_filter_enabled=True,
                      trend_timeframe="15m") == {"PULLBACK": "5m", "EXECUTION": "1m", "TREND": "15m"}
    assert timeframes("swing", trend_filter_enabled=True) == {"PULLBACK": "1h", "EXECUTION": "15m", "TREND": "1d"}
    several = instances({"name": "t", "params": {"profile": "intraday", "timeframes": ["1m", "5m", "15m"]}},
                        TrafficLightStrategy, DEFAULT_PROFILES)
    assert [i.name for i in several] == ["t:intraday:1m", "t:intraday:5m", "t:intraday:15m"]


@pytest.mark.parametrize("timeframe,params", [
    (None, {"setup_timeframe": "1d"}), (None, {"setup_timeframe": "5m", "execution_timeframe": "15m"}),
    (None, {"trend_filter_enabled": True, "trend_timeframe": "5m"}), ("5m", {"setup_timeframe": "5m"}),
    ("5m", {"timeframe_fallback_enabled": True})])
def test_candles_that_make_no_sense_are_refused(timeframe, params):
    with pytest.raises(ValueError):
        timeframes("intraday", timeframe, **params)


def test_a_five_minute_setup_is_only_known_when_its_second_candle_is_complete():
    # 09:48 makes the high of the second candle: it belongs to the range and can't break it
    data = bars({"09:40": GREEN, "09:45": RED, "09:48": (99, 104, 99, 104), "09:49": (104, 104, 99, 99),
                 "09:52": (99, 105, 99, 105)})
    t = one(replay(data, timeframe="5m"))
    assert (hhmm(t["entry_ts"]), t["entry_price"]) == ("09:52", 104.05)


def test_the_trend_filter_uses_completed_candles_only():
    # 15m closes fall until 10:15, then the forming candle jumps up: the filter must not see it
    data = bars({"09:15": (110,) * 4, "09:30": (106,) * 4, "09:45": (103,) * 4, "10:00": (99,) * 4,
                 "10:16": GREEN, "10:17": RED, "10:20": (99, 115, 99, 99)})
    trend = dict(trend_filter_enabled=True, trend_timeframe="15m", trend_sma_period=3)
    assert one(replay(data))["direction"] == "BUY"
    res = replay(data, **trend)
    assert outcomes(res)[0] == ("10:18", "ENTRY_REJECTED", "AGAINST_TREND") and not res.trades


def test_cutting_off_the_future_never_changes_a_decision():
    """Synthetic prices: whatever comes after 13:00 can't change what happened before."""
    days = trading_days(date(2026, 12, 19), 3)
    full = minute_candles(7, days, vol=0.6, seed=3)
    noon = ist(13, 0, day=days[-1])
    seen = []
    for data in (full, [c for c in full if c.start < noon]):
        res = replay([c.copy() for c in data], timeframe="5m", max_trades_per_day=0, max_consecutive_losses=0)
        seen.append([(t["entry_ts"], t["entry_price"], t["direction"], t["initial_stop"]) for t in res.trades
                     if t["entry_ts"] < noon.isoformat()])
    assert seen[0] == seen[1] and len(seen[0]) > 5


def test_a_replay_gives_the_same_result_twice_and_trades_come_from_recorded_setups():
    data = minute_candles(7, trading_days(date(2026, 12, 19), 3), vol=0.6, seed=5)
    a, b = (replay([c.copy() for c in data], max_trades_per_day=0, max_consecutive_losses=0) for _ in range(2))
    assert a.trades == b.trades and len(a.trades) > 20
    known = {s["details"]["id"]: s["details"] for s in a.setups}
    for t in a.trades:
        s = known[t["details"]["signal"]["setup"]]
        assert t["entry_ts"] >= s["confirmed"] and s["events"][0]["event"] == "SETUP_DETECTED"
        assert (s["trade"]["entry"], s["trade"]["exit"]) == (t["entry_price"], t["exit_price"])
        assert t["entry_price"] >= s["buy_above"] if t["direction"] == "BUY" else t["entry_price"] <= s["sell_below"]


def test_options_are_not_replayed_without_option_history():
    res = replay(bars({**PAIR, **BREAK}), execution_mode="option_buying")
    assert not res.trades and "no option history" in res.setups[0]["reasons"][0]


def test_an_index_is_followed_in_points_only_when_asked():
    data = bars({**PAIR, **BREAK, "10:00": (103, 112, 103, 112)})
    refused = replay(data, inst=INDEX)
    assert not refused.trades and refused.setups[0]["reasons"] == ["an index can't be traded directly"]
    t = one(replay(data, inst=INDEX, index_points=True))
    assert t["charges"] == 0 and t["net_pnl"] == t["gross_pnl"] == pytest.approx(8.1)


# ------------------------------------------------------------------------- settings
@pytest.mark.parametrize("bad", [
    {"maximum_rnage": 3}, {"maximum_range": 100}, {"maximum_range": {"points": 1, "percent": 2}},
    {"maximum_range": {"points": -1}}, {"maximum_range": {"money": 50}}, {"breakout_buffer": {"atr": 1}},
    {"breakout_confirmation": "close"}, {"setup_replacement_policy": "x"}, {"risk_reward_ratio": 0},
    {"max_trades_per_day": -1}, {"quantity": 0}, {"entry_start_time": "10:00"}, {"trend_filter_enabled": "yes"},
    {"entry_start_time": "11:00", "entry_end_time": "10:00"}, {"per_symbol": {"NSE:ABC": {"risk_reward_ratio": 3}}}])
def test_wrong_settings_are_refused(bad):
    with pytest.raises(ValueError):
        TrafficLightParams.parse(bad)


def test_defaults_are_the_cautious_baseline():
    p = TrafficLightParams.parse({})
    assert (p.risk_reward_ratio, p.breakout_confirmation, p.max_trades_per_day, p.max_consecutive_losses) == (
        2.0, "intrabar", 1, 3)
    assert not (p.trend_filter_enabled or p.timeframe_fallback_enabled) and p.execution_mode == "direct"
    assert load_strategy_class("algotrade.strategies.traffic_light:TrafficLightStrategy") is TrafficLightStrategy
