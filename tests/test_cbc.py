"""Consolidation Breakout Continuation (CBC V1): the rules on hand-built candles, the configuration,
and one replay from scanner signal to exit. Hand-made prices only; nothing here says anything about
profit or win rate."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from algotrade.models import Candle, Instrument, InstrumentType
from algotrade.scanners.store import ScannerStore
from algotrade.strategies.cbc import CBCStrategy
from algotrade.strategies.cbc.machine import (ENTRY_READY, EXPIRED, EXTENDED, IMPULSE, INVALIDATED, PULLBACK,
                                              REJECTED, WATCHING, Bar, Moment, Opportunity, ScannerSignal, immediate,
                                              step)
from algotrade.strategies.cbc.params import CBCParams, ConfigError, check_pair, effective_scanner
from algotrade.strategies.cbc.research import VARIANTS
from algotrade.strategy.instances import instances, replay_instance
from algotrade.strategy_replay import run_strategy_replay
from algotrade.timeframes import DEFAULT_PROFILES

from .conftest import ist, make_cfg

WED = date(2026, 12, 16)
SCANNER = {"timeframe": "15m", "min_sessions": 4, "max_sessions": 6, "atr_period": 3, "max_efficiency": None,
           "fresh_sessions": 4, "max_distance_atr": 3, "volume_dominance": False, "volume_distribution": False}


# ------------------------------------------------------------------ the rules
def signal(sign=1, level=100.0, scanner_atr=2.0, fresh=4, max_distance=1.5) -> ScannerSignal:
    t = ist(10, 0, day=WED)
    return ScannerSignal("ABC:15m:x", "ABC", sign, "breakout" if sign > 0 else "breakdown", level, 98.0, level,
                         scanner_atr, "15m", t - timedelta(minutes=15), t, t, fresh, max_distance)


def mirror(rows):
    """The same candles upside down around 100: a breakdown instead of a breakout."""
    return [(200 - o, 200 - l, 200 - h, 200 - c, v) for o, h, l, c, v in rows]


def bars(rows) -> list[Bar]:
    t = ist(10, 0, day=WED)
    return [Bar(t + timedelta(minutes=5 * i), t + timedelta(minutes=5 * i + 5), o, h, l, c, v)
            for i, (o, h, l, c, v) in enumerate(rows)]


# level 100, execution ATR 1: an impulse to 102, a pullback to 101.0 (50%), a candle closing above both
IMPULSE_UP = [(100.2, 101.5, 100.0, 101.3, 900), (101.3, 102.0, 101.2, 101.9, 800)]
PULLBACK_DOWN = [(101.9, 101.7, 101.3, 101.4, 400), (101.4, 101.6, 101.0, 101.2, 300)]
TRIGGER = (101.2, 101.9, 101.1, 101.8, 600)
LONG = IMPULSE_UP + PULLBACK_DOWN + [TRIGGER]


def run(rows, p=None, sign=1, atr=1.0, moments=None, **sig):
    p = p or CBCParams.parse({"scanner": {"params": {}}})
    o = Opportunity(signal(sign, **sig), atr, ist(10, 0, day=WED))
    out = None
    for i, b in enumerate(bars(rows)):
        out = step(o, b, (moments or {}).get(i, Moment(1)), p) or out
    return o, out


def params(**tables) -> CBCParams:
    return CBCParams.parse({"scanner": {"params": {}}, **tables})


def test_a_bullish_continuation():
    o, d = run(LONG)
    assert [t["to"] for t in o.transitions] == [IMPULSE, PULLBACK, ENTRY_READY]
    assert o.state == ENTRY_READY and d is not None
    assert d.close == 101.8 and d.stop == pytest.approx(100.9)        # pullback low 101.0 - 0.10 ATR
    assert d.retracement == pytest.approx(0.5) and d.pullback_candles == 2 and d.target_rr == 3.0
    assert d.max_price == pytest.approx(102.9)  # nearer of the proximity (103) and 2 ATR of stop
    assert d.min_price == pytest.approx(101.15)  # 0.25 ATR of stop
    f = o.features()
    assert (f["impulse_extreme"], f["pullback_low"], f["pullback_candles"]) == (102.0, 101.0, 2)
    assert f["volume_contraction"] == pytest.approx(350 / 850)


def test_a_bearish_breakdown_is_the_same_rules_upside_down():
    o, d = run(mirror(LONG), sign=-1)
    up, _ = run(LONG)
    assert [t["to"] for t in o.transitions] == [t["to"] for t in up.transitions]
    assert d.stop == pytest.approx(200 - 100.9) and d.max_price == pytest.approx(200 - 102.9)
    assert d.min_price == pytest.approx(200 - 101.15) and d.retracement == pytest.approx(0.5)


def test_a_move_short_of_one_atr_is_no_impulse():
    o, d = run([(100.2, 100.9, 100.0, 100.8, 1)] * 3)
    assert o.state == WATCHING and d is None


def test_a_close_back_through_the_level_invalidates():
    o, d = run(IMPULSE_UP + [(101.9, 101.9, 99.5, 99.8, 1)] + [TRIGGER])
    assert (o.state, o.outcome, o.reasons, d) == (INVALIDATED, INVALIDATED, ["CLOSED_THROUGH_LEVEL"], None)


def test_a_pullback_deeper_than_allowed_invalidates():
    o, _ = run(IMPULSE_UP + [(101.9, 101.7, 100.5, 100.6, 1)])  # 75% of the impulse
    assert o.reasons == ["RETRACEMENT_TOO_DEEP"] and o.state == INVALIDATED


def test_a_shallow_or_short_pullback_is_no_entry_yet():
    o, d = run(IMPULSE_UP + [(101.9, 101.95, 101.7, 101.8, 1)] * 2 + [TRIGGER])
    assert d is None and o.state == PULLBACK, "15% retracement is short of the 25% minimum"
    o, d = run(LONG, params(pullback={"min_candles": 3}))
    assert d is None and o.state == PULLBACK


def test_a_pullback_longer_than_allowed_invalidates():
    o, _ = run(IMPULSE_UP + PULLBACK_DOWN + [(101.2, 101.3, 101.1, 101.2, 1)], params(pullback={"max_candles": 2}))
    assert o.reasons == ["PULLBACK_TOO_LONG"]


def test_a_new_extreme_starts_the_impulse_again():
    o, _ = run(IMPULSE_UP + PULLBACK_DOWN[:1] + [(101.4, 102.5, 101.3, 101.5, 1)])
    assert [t["reason"] for t in o.transitions][-1] == "NEW_EXTREME" and o.state == IMPULSE
    assert o.impulse_extreme == 102.5 and o.pullback == []


def test_the_trigger_must_close_above_the_two_candles_before_it():
    o, d = run(IMPULSE_UP + PULLBACK_DOWN + [(101.2, 101.6, 101.1, 101.55, 1)])
    assert d is None and o.state == PULLBACK  # 101.55 is below 101.6, the high before it


def test_a_trigger_breaking_the_pullback_low_is_no_entry():
    o, d = run(IMPULSE_UP + PULLBACK_DOWN + [(101.2, 101.9, 100.95, 101.8, 1)])
    assert d is None


def test_stops_outside_the_limits_are_refused():
    o, d = run(LONG, atr=0.4)  # 0.84 of risk is 2.1 ATR
    assert d is None and (o.state, o.outcome, o.reasons) == (INVALIDATED, REJECTED, ["STOP_TOO_WIDE"])
    o, d = run(LONG, params(risk={"min_stop_atr": 1.0}))  # 0.9 of risk is 0.9 ATR
    assert d is None and o.reasons == ["STOP_TOO_TIGHT"]


def test_an_entry_too_far_from_the_level_or_outside_the_window_is_refused():
    o, _ = run(LONG, scanner_atr=1.0)  # 101.8 is 1.8 scanner ATR from the level, beyond 1.5
    assert o.reasons == ["EXTENDED_AT_ENTRY"]
    o, _ = run(LONG, moments={4: Moment(1, in_window=False)})
    assert o.reasons == ["SESSION_RESTRICTED"] and o.outcome == REJECTED


def test_the_signal_expires_with_the_scanner_freshness_and_the_setup_times_out():
    o, _ = run(LONG, moments={2: Moment(4)})
    assert (o.state, o.reasons) == (EXPIRED, ["SIGNAL_EXPIRED"])
    o, _ = run(LONG, params(entry={"max_setup_candles": 3}))
    assert o.reasons == ["SETUP_TIMEOUT"]


def test_extended_comes_back_to_watching_and_an_ended_setup_stays_ended():
    far = [(100.2, 100.9, 100.6, 100.8, 1), (100.8, 100.8, 100.2, 100.3, 1)]
    o, _ = run(far, scanner_atr=0.4)  # 0.8 above is 2 scanner ATR, beyond 1.5; 0.3 is back within
    assert [t["to"] for t in o.transitions] == [EXTENDED, WATCHING]
    o, _ = run(IMPULSE_UP + [(101.9, 101.9, 99.5, 99.8, 1)] + LONG)
    assert o.state == INVALIDATED and len(o.transitions) == 2, "never active again"


def test_contraction_filters_are_off_by_default_and_work_when_on():
    loud = IMPULSE_UP + [r[:4] + (5000,) for r in PULLBACK_DOWN] + [TRIGGER]
    assert run(loud)[1] is not None
    assert run(loud, params(pullback={"volume_contraction": True}))[1] is None
    assert run(LONG, params(pullback={"range_contraction": True, "max_range_ratio": 0.3}))[1] is None


def test_the_baseline_enters_at_once_with_the_stop_beyond_the_level():
    p = params(entry={"model": "immediate"})
    o = Opportunity(signal(), 1.0, ist(10, 0, day=WED))
    d = immediate(o, 100.5, ist(10, 0, day=WED), Moment(1), p)
    assert d.stop == pytest.approx(99.9) and o.state == ENTRY_READY
    o = Opportunity(signal(), 1.0, ist(10, 0, day=WED))
    assert immediate(o, 100.05, ist(10, 0, day=WED), Moment(1), p) is None and o.reasons == ["STOP_TOO_TIGHT"]


# ------------------------------------------------------------------ the configuration
def saved(tmp_path, **params) -> str:
    path = tmp_path / "scanners.json"
    ScannerStore(path).save_scanner({"name": "Tight ranges", "kind": "consolidation", "params": params})
    ScannerStore(path).save_scanner({"name": "Volume", "kind": "liquidity", "params": {}})
    return str(path)


def test_a_saved_scanner_with_this_deployment_s_timeframe_and_never_changed(tmp_path):
    store = saved(tmp_path, timeframe="1d", min_sessions=10)
    before = (tmp_path / "scanners.json").read_text()
    got = effective_scanner(CBCParams.parse({"scanner": {"config_ref": "tight RANGES", "timeframe": "1h",
                                                         "store": store, "overrides": {"fresh_sessions": 3}}}).scanner)
    assert got["params"]["timeframe"] == "1h" and got["params"]["min_sessions"] == 10
    assert got["params"]["fresh_sessions"] == 3 and got["saved"]["timeframe"] == "1d" and got["source"] == "saved"
    assert (tmp_path / "scanners.json").read_text() == before


@pytest.mark.parametrize("scanner, why", [
    ({"config_ref": "Nope"}, "no saved scanner"),
    ({"config_ref": "Volume"}, "not a consolidation scanner"),
    ({"config_ref": "Tight ranges", "timeframe": "1w"}, "not supported"),
    ({"config_ref": "Tight ranges", "overrides": {"timeframe": "7m"}}, "scanner:"),
    ({"config_ref": "Tight ranges", "overrides": {"provisional": True}}, "confirmed signals only"),
    ({"config_ref": "Tight ranges", "overrides": {"breakout": False, "breakdown": False}}, "no breakouts"),
    ({"config_ref": "Tight ranges", "params": {}}, "not both"),
    ({}, "not both or neither"),
])
def test_scanner_settings_that_can_t_work_are_refused(tmp_path, scanner, why):
    store = saved(tmp_path)
    with pytest.raises(ConfigError, match=why):
        effective_scanner(CBCParams.parse({"scanner": {**scanner, "store": store}}).scanner)


def test_unknown_or_impossible_settings_are_refused():
    for bad, why in [({"stop": {}}, "unknown CBC settings"), ({"risk": {"targets": 3}}, "unknown settings in risk"),
                     ({"execution": {"timeframe": "3m"}}, "not supported"),
                     ({"pullback": {"min_retracement": 0.8}}, "min_retracement"),
                     ({"risk": {"min_stop_atr": 3}}, "min_stop_atr"), ({"entry": {"model": "limit"}}, "entry.model")]:
        with pytest.raises(ConfigError, match=why):
            params(**bad)


@pytest.mark.parametrize("pair", [("15m", "15m"), ("15m", "5m"), ("1h", "1h"), ("1h", "15m"), ("1h", "5m"),
                                  ("1d", "15m"), ("1d", "5m"), ("4h", "1h")])
def test_supported_timeframe_pairs(pair):
    check_pair(*pair, overnight=False)


@pytest.mark.parametrize("pair, why", [(("5m", "15m"), "longer"), (("15m", "2m"), "whole"), (("1h", "1d"), "longer")])
def test_unsupported_timeframe_pairs(pair, why):
    with pytest.raises(ConfigError, match=why):
        check_pair(*pair, overnight=False)


def entry(scanner=None, execution="5m", **more) -> dict:
    return {"name": "cbc", "replay_only": True,
            "params": {"scanner": {"params": {**SCANNER, **(scanner or {})}}, "execution": {"timeframe": execution,
                                                                                         "atr_period": 3}, **more}}


def test_each_deployment_gets_its_own_candles_and_settings():
    one = instances(entry({"timeframe": "1h"}, "15m"), CBCStrategy, DEFAULT_PROFILES)[0]
    two = instances(entry({"timeframe": "1d"}, "5m", risk={"target_rr": 2.0}), CBCStrategy, DEFAULT_PROFILES)[0]
    assert {r: str(t) for r, t in one.timeframes.items()} == {"SCANNER": "1h", "EXECUTION": "15m"}
    assert {r: str(t) for r, t in two.timeframes.items()} == {"SCANNER": "1d", "EXECUTION": "5m"}
    a, b = CBCStrategy("a", [7], one.params), CBCStrategy("b", [7], two.params)
    assert (a.p.risk.target_rr, b.p.risk.target_rr) == (3.0, 2.0) and a.stocks is not b.stocks
    with pytest.raises(ValueError, match="don't set timeframe"):
        replay_instance(entry(), CBCStrategy, DEFAULT_PROFILES, "intraday", "5m")


def test_volume_candles_come_along_only_when_the_scanner_wants_them():
    tfs = lambda **s: {r: str(t) for r, t in instances(entry({**s, "volume_dominance": True}, "5m"), CBCStrategy,
                                                      DEFAULT_PROFILES)[0].timeframes.items()}
    assert tfs(timeframe="1d") == {"SCANNER": "1d", "EXECUTION": "5m", "VOLUME": "15m"}
    assert tfs(timeframe="1h") == {"SCANNER": "1h", "EXECUTION": "5m"}, "1h volume is read from 5m, the execution candles"


def test_it_refuses_to_paper_trade_or_trade_live():
    inst = instances(entry(), CBCStrategy, DEFAULT_PROFILES)[0]
    s = CBCStrategy("cbc", [7], inst.params)
    for mode in ("paper", "live"):
        with pytest.raises(ValueError, match="historical research and replays only"):
            s.configure_runtime({"run_mode": mode})
    s.configure_runtime({"run_mode": "replay"})


def test_research_compares_fixed_targets_and_the_baseline():
    assert set(VARIANTS) == {"configured", "target_2r", "target_3r", "target_4r", "target_5r", "baseline"}
    assert VARIANTS["baseline"]["params"] == {"entry": {"model": "immediate"}}
    assert VARIANTS["target_5r"]["params"] == {"risk": {"target_rr": 5.0}}


# ------------------------------------------------------------------ a replay
STOCK = Instrument(7, "ABC", "NSE", InstrumentType.EQ, 1, 0.05)
FLAT = [(100.0, 100.3, 99.7, 100.2), (100.2, 100.3, 99.7, 99.8)]
WEDNESDAY = {  # 5-minute candles after a quiet range 99.7-100.3
    "10:00": (100.0, 100.3, 99.9, 100.2), "10:05": (100.2, 100.6, 100.1, 100.5), "10:10": (100.5, 100.8, 100.4, 100.7),
    "10:15": (100.7, 101.4, 100.6, 101.3), "10:20": (101.3, 101.6, 101.2, 101.5),  # the impulse to 101.6
    "10:25": (101.5, 101.5, 101.1, 101.2), "10:30": (101.2, 101.3, 100.9, 101.0),  # the pullback to 100.9
    "10:35": (101.0, 101.58, 100.95, 101.55),                                       # the trigger
    "10:40": (101.6, 101.7, 101.5, 101.6), "10:45": (101.6, 102.5, 101.6, 102.4),
    "10:50": (102.4, 103.5, 102.3, 103.4), "10:55": (103.4, 104.2, 103.3, 104.1),
}


def five_minutes(day: date, changes: dict | None = None) -> list[Candle]:
    out, t, i, after = [], ist(9, 15, day=day), 0, None
    while t < ist(15, 30, day=day):
        row = (changes or {}).get(f"{t:%H:%M}")
        if row:
            after = row[3]
        elif after is not None:
            row = (after,) * 4
        else:
            row = FLAT[i % 2]
        out.append(Candle(7, 5, t, *row, 1000, True))
        t, i = t + timedelta(minutes=5), i + 1
    return out


def test_a_replay_from_the_scanner_signal_to_the_target(tmp_path):
    from algotrade.journal import StrategyDB

    inst = replay_instance(entry(), CBCStrategy, DEFAULT_PROFILES, "intraday")
    data = five_minutes(date(2026, 12, 14)) + five_minutes(date(2026, 12, 15)) + five_minutes(WED, WEDNESDAY)
    db = StrategyDB(tmp_path / "replay.sqlite", "replay")
    try:
        res = run_strategy_replay(CBCStrategy, inst, "cbc", make_cfg(), {"ABC": STOCK}, {"ABC": data}, None, WED, db)
        setups = [dict(r) for r in db.query("SELECT outcome, reasons, details FROM setups")]
    finally:
        db.close()
    assert len(res.trades) == 1, (res.trades, res.rejections, setups)
    t = res.trades[0]
    assert t["direction"] == "BUY" and t["entry_ts"].startswith("2026-12-16T10:40")
    assert t["entry_price"] == 101.6, "filled at the open after the trigger candle"
    details = json.loads(setups[-1]["details"])
    stop = details["decision"]["stop"]
    assert t["initial_stop"] == pytest.approx(stop, abs=0.05) and stop < 100.9
    assert t["initial_risk"] == pytest.approx(101.6 - t["initial_stop"], abs=1e-3)
    assert t["exit_reason"] == "TARGET" and t["exit_price"] == pytest.approx(101.6 + 3 * t["initial_risk"], abs=0.05)
    assert setups[-1]["outcome"] == "TRADED"
    assert [x["to"] for x in details["transitions"]] == [WATCHING, IMPULSE, PULLBACK, ENTRY_READY, "ENTERED", "COMPLETED"]
    assert details["signal"]["scanner_timeframe"] == "15m" and details["signal"]["level"] == 100.3
    assert details["config"]["strategy"]["execution"]["timeframe"] == "5m"


def test_the_replay_decides_only_on_what_had_happened(tmp_path):
    """Changing the candles after the entry decision changes nothing about the decision."""
    inst = replay_instance(entry(), CBCStrategy, DEFAULT_PROFILES, "intraday")
    later = {**WEDNESDAY, "10:45": (101.6, 101.6, 99.0, 99.2), "10:50": (99.2, 99.3, 99.0, 99.1), "10:55": (99.1,) * 4}
    got = []
    for changes in (WEDNESDAY, later):
        data = five_minutes(date(2026, 12, 14)) + five_minutes(date(2026, 12, 15)) + five_minutes(WED, changes)
        res = run_strategy_replay(CBCStrategy, inst, "cbc", make_cfg(), {"ABC": STOCK}, {"ABC": data}, None, WED)
        got.append(res.trades[0])
    assert [(t["entry_ts"], t["entry_price"], t["initial_stop"]) for t in got] == \
        [(got[0]["entry_ts"], got[0]["entry_price"], got[0]["initial_stop"])] * 2
    assert got[1]["exit_reason"] == "STOP_LOSS"


def test_the_research_report_counts_the_funnel_and_keeps_the_config(tmp_path):
    from algotrade.journal import StrategyDB
    from algotrade.strategies.cbc import research

    inst = replay_instance(entry(), CBCStrategy, DEFAULT_PROFILES, "intraday")
    data = five_minutes(date(2026, 12, 14)) + five_minutes(date(2026, 12, 15)) + five_minutes(WED, WEDNESDAY)
    db = StrategyDB(tmp_path / "replay.sqlite", "replay")
    try:
        res = run_strategy_replay(CBCStrategy, inst, "cbc", make_cfg(), {"ABC": STOCK}, {"ABC": data}, None, WED, db)
    finally:
        db.close()
    market = {"timeframes": inst.timeframes, "params": inst.params, "variants": {"configured": VARIANTS["configured"]},
              "strategy": "cbc CBC_V1", "label": "hand-made candles", "profile": "intraday"}
    text = research.report({"configured": res}, {"configured": tmp_path}, market, tmp_path)
    row = json.loads((tmp_path / "research.json").read_text(encoding="utf-8"))["table"][0]
    assert (row["scanner_signals"], row["qualified_entries"], row["trades"], row["target_hit_rate"]) == (1, 1, 1, 1.0)
    assert row["screening_sample"] is True and row["combination"] == "SCANNER 15m / EXECUTION 5m"
    config = json.loads((tmp_path / "cbc_config.json").read_text(encoding="utf-8"))["configured"]
    assert config["scanner"]["params"]["min_sessions"] == 4 and config["strategy"]["risk"]["target_rr"] == 3.0
    assert "screening sample" in text and (tmp_path / "research_metrics.csv").exists()
