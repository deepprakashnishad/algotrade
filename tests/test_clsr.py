"""Consolidation Liquidity Sweep Reversal (CLSR V1): the rules on hand-built candles, swing pivots and
when they are known, the configuration, and replays from scanner sweep to exit in both directions.
Hand-made prices only; nothing here says anything about profit or win rate."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from algotrade.indicators import WilderDMI
from algotrade.journal import StrategyDB
from algotrade.models import Candle, Instrument, InstrumentType
from algotrade.scanners.store import ScannerStore
from algotrade.strategies.cbc import CBCStrategy
from algotrade.strategies.clsr import CLSRStrategy
from algotrade.strategies.clsr import research
from algotrade.strategies.clsr.machine import (ENTRY_READY, EXPIRED, EXTENDED, INVALIDATED, PULLBACK, REJECTED,
                                               STRUCTURE_SHIFT, WATCHING, Bar, Moment, Reversal, ScannerSignal,
                                               immediate, step)
from algotrade.strategies.clsr.params import CLSRParams
from algotrade.strategies.consolidation_signals.config import ConfigError, effective_scanner
from algotrade.strategies.consolidation_signals.structure import last_swing, swings
from algotrade.strategy.instances import instances, replay_instance
from algotrade.strategy_replay import run_strategy_replay
from algotrade.timeframes import DEFAULT_PROFILES

from .conftest import ist, make_cfg

WED = date(2026, 12, 16)


# ------------------------------------------------------------------ hand-built candles
def bars(rows, start=ist(9, 45, day=WED)) -> list[Bar]:
    return [Bar(start + timedelta(minutes=5 * i), start + timedelta(minutes=5 * i + 5), o, h, l, c, v)
            for i, (o, h, l, c, *rest) in enumerate(rows) for v in [rest[0] if rest else 100]]


def mirror(rows):
    """The same candles upside down around 100: a bearish sweep instead of a bullish one."""
    return [(200 - o, 200 - l, 200 - h, 200 - c, *rest) for o, h, l, c, *rest in rows]


# Support 100 (swept to 99.0 and reclaimed), resistance 112. A swing high of 102.4 at h2, known once
# h4 completed; the sweep low 99.0 at h4; the reclaim h5. Activation after h5.
HISTORY = [(102.0, 102.2, 101.6, 101.8), (101.8, 102.0, 101.3, 101.5), (101.5, 102.4, 101.4, 101.6),
           (101.6, 101.9, 100.5, 100.7), (100.7, 100.9, 99.0, 99.4), (99.4, 100.6, 99.3, 100.4)]
WAIT = [(100.4, 101.2, 100.3, 101.0)]
SHIFT = [(101.0, 103.0, 100.9, 102.8)]                                       # closes above 102.4 + 0.05 ATR
PULL = [(102.8, 102.85, 101.8, 102.0, 40), (102.0, 102.1, 101.2, 101.4, 30)]  # back to 101.2: 45% of 99.0-103.0
TRIGGER = [(101.4, 102.95, 101.3, 102.9)]                                     # closes above 102.85
LONG = WAIT + SHIFT + PULL + TRIGGER


def signal(sign=1, resistance=112.0, scanner_atr=2.0, max_distance=2.0, fresh=4, sweep=99.0) -> ScannerSignal:
    level = 100.0
    support, resistance = (level, resistance) if sign > 0 else (200 - resistance, level)
    t = ist(10, 15, day=WED)
    record = {"sweep_extreme": sweep if sign > 0 else 200 - sweep, "penetration_atr": 0.5, "event_candles": 1}
    return ScannerSignal("ABC:1h:x", "ABC", sign, "bullish_sweep" if sign > 0 else "bearish_sweep", level, support,
                         resistance, scanner_atr, "1h", t - timedelta(hours=1), t, t, fresh, max_distance, record)


def params(**tables) -> CLSRParams:
    return CLSRParams.parse({"scanner": {"params": {}}, **tables})


def run(rows, p=None, sign=1, history=HISTORY, atr=1.0, moments=None, **sig):
    p = p or params()
    flip = (lambda x: x) if sign > 0 else mirror
    before = bars(flip(history))
    o = Reversal(signal(sign, **sig), atr, before[-1].end if before else ist(10, 15, day=WED), bars=before, first=len(before))
    out = None
    for i, b in enumerate(bars(flip(rows), start=ist(10, 15, day=WED))):
        out = step(o, b, (moments or {}).get(i, Moment(1)), p) or out
    return o, out


def test_a_bullish_sweep_reversal():
    o, d = run(LONG)
    assert [t["to"] for t in o.transitions] == [STRUCTURE_SHIFT, PULLBACK, ENTRY_READY]
    assert o.shift["broken_level"] == 102.4 and o.anchor == 99.0, "anchored at the sweep low"
    assert d.close == 102.9 and d.stop == pytest.approx(101.1)  # pullback low 101.2 - 0.10 ATR
    assert d.retracement == pytest.approx(0.45) and d.pullback_candles == 2
    assert d.max_price == pytest.approx(103.1)  # 2 ATR from the stop; reward (103.825) and proximity (104) are farther
    assert d.min_price == pytest.approx(101.35)
    f = o.features()
    assert (f["impulse_extreme"], f["impulse_size_atr"], f["candles_to_shift"]) == (103.0, pytest.approx(4.0), 2)
    assert (f["pullback_low"], f["pullback_high"], f["volume_contraction"]) == (101.2, 102.85, pytest.approx(35 / 100))


def test_a_bearish_sweep_is_the_same_rules_upside_down():
    o, d = run(LONG, sign=-1)
    up, _ = run(LONG)
    assert [t["to"] for t in o.transitions] == [t["to"] for t in up.transitions]
    assert o.shift["broken_level"] == pytest.approx(200 - 102.4) and o.anchor == pytest.approx(101.0)
    assert d.stop == pytest.approx(200 - 101.1) and d.max_price == pytest.approx(200 - 103.1)
    assert d.min_price == pytest.approx(200 - 101.35) and d.retracement == pytest.approx(0.45)


# ------------------------------------------------------------------ swing pivots
def test_a_pivot_is_known_only_once_its_right_candles_have_completed():
    b = bars(HISTORY)
    assert last_swing(b[:4], 2, 2, 1) is None, "h2 needs h3 and h4"
    s = last_swing(b[:5], 2, 2, 1)
    assert (s.index, s.price, s.confirmed, s.known_at) == (2, 102.4, 4, b[4].end)
    assert [x.price for x in swings(b, 2, 2, -1)] == [], "h4's low needs two candles after it"
    assert [x.price for x in swings(bars(mirror(HISTORY)), 2, 2, -1)] == [pytest.approx(200 - 102.4)]


def test_the_most_recent_swing_is_used_even_if_lower():
    rows = [(1, 5, 0, 1), (1, 6, 0, 1), (1, 9, 0, 1), (1, 6, 0, 1), (1, 5, 0, 1), (1, 7, 0, 1), (1, 6, 0, 1), (1, 5, 0, 1)]
    assert [x.price for x in swings(bars(rows), 2, 2, 1)] == [9, 7]


def test_a_swing_is_used_only_after_the_candle_that_confirms_it():
    """h2's high is confirmed by the first candle after the activation; only the next one may break it."""
    o, _ = run([(100.7, 100.9, 99.2, 100.2)], history=HISTORY[:4])
    assert o.state == WATCHING
    o, _ = run([(100.7, 100.9, 99.2, 100.2), (100.2, 102.6, 100.1, 102.5)], history=HISTORY[:4])
    assert o.state == STRUCTURE_SHIFT and o.shift["broken_level"] == 102.4
    assert o.shift["swing"]["known_at"] == o.bars[4].end.isoformat() and o.shift["at"] == o.bars[5].end.isoformat()


def test_a_newer_swing_confirmed_by_the_candle_itself_is_the_one_to_break():
    """At h8's successor's close, the swing high of 103.0 (h7) has just been confirmed: closing above
    the older 102.4 is no structure shift while it stands."""
    later = HISTORY + [(100.4, 101.0, 100.3, 100.9), (100.9, 103.0, 100.8, 101.5), (101.5, 102.0, 101.2, 101.8)]
    o, _ = run([(101.8, 102.7, 101.7, 102.6)], history=later)
    assert o.state == WATCHING
    o, _ = run([(101.8, 102.7, 101.7, 102.6), (102.6, 103.3, 102.5, 103.2)], history=later)
    assert o.state == STRUCTURE_SHIFT and o.shift["broken_level"] == 103.0


def test_a_close_short_of_the_penetration_is_no_structure_shift():
    o, _ = run(WAIT + [(101.0, 102.6, 100.9, 102.44)])  # 102.4 + 0.05 ATR is 102.45
    assert o.state == WATCHING
    o, _ = run(WAIT + [(101.0, 102.6, 100.9, 102.44)], params(structure={"shift_atr": 0.0}))
    assert o.state == STRUCTURE_SHIFT


def test_a_weak_impulse_is_refused_when_the_filter_is_on():
    o, _ = run(LONG, params(impulse={"min_atr": 5.0}))
    assert o.state == WATCHING and o.notes[0]["reason"] == "WEAK_IMPULSE"


# ------------------------------------------------------------------ pullback and entry
def test_a_shallow_short_or_unconfirmed_pullback_is_no_entry_yet():
    o, d = run(WAIT + SHIFT + [(102.8, 102.9, 102.5, 102.6)] * 2 + TRIGGER)  # 12.5%: short of 25%
    assert d is None and o.state == PULLBACK
    o, d = run(LONG, params(pullback={"min_candles": 3}))
    assert d is None and o.state == PULLBACK
    o, d = run(WAIT + SHIFT + PULL + [(101.4, 102.8, 101.3, 102.7)])  # not above 102.85
    assert d is None and o.state == PULLBACK


def test_a_pullback_too_deep_or_too_long_invalidates():
    o, _ = run(WAIT + SHIFT + [(102.8, 102.85, 100.1, 100.3)])  # 72.5%
    assert o.reasons == ["RETRACEMENT_TOO_DEEP"]
    o, _ = run(WAIT + SHIFT + PULL + [(101.4, 101.5, 101.3, 101.4)], params(pullback={"max_candles": 2}))
    assert o.reasons == ["PULLBACK_TOO_LONG"]


def test_a_new_extreme_continues_the_impulse():
    o, _ = run(WAIT + SHIFT + PULL[:1] + [(102.0, 103.5, 101.9, 102.1)])
    assert o.state == STRUCTURE_SHIFT and o.transitions[-1]["reason"] == "NEW_EXTREME" and o.impulse_extreme == 103.5


def test_the_reclaim_and_the_sweep_extreme_must_hold():
    o, _ = run(WAIT + [(101.0, 101.1, 99.5, 99.8)])
    assert (o.state, o.reasons) == (INVALIDATED, ["RECLAIM_LOST"])
    o, _ = run(WAIT + [(101.0, 101.1, 98.9, 100.2)])
    assert o.reasons == ["SWEEP_EXTREME_BROKEN"], "a wick below the sweep low is enough"
    o, _ = run(LONG[:-1] + [(101.4, 101.5, 99.5, 99.7)] + TRIGGER)
    assert o.state == INVALIDATED and len(o.transitions) == 3, "and nothing reactivates it"


# ------------------------------------------------------------------ stops and reward
def test_the_sweep_extreme_stop_model():
    o, d = run(LONG, params(risk={"stop_model": "sweep_extreme"}))
    assert d is None and o.reasons == ["STOP_TOO_WIDE"]  # 102.9 - 98.9 is 4 ATR
    o, d = run(LONG, params(risk={"stop_model": "sweep_extreme", "max_stop_atr": 5.0, "min_available_rr": 2.0}))
    assert d.stop == pytest.approx(98.9) and d.max_price == pytest.approx((112 + 2 * 98.9) / 3)
    o, d = run(LONG, params(risk={"stop_model": "sweep_extreme", "max_stop_atr": 5.0}))
    assert o.reasons == ["INSUFFICIENT_REWARD"], "9.1 of room is 2.3R of a 4.0 risk"


def test_not_enough_room_to_the_opposite_boundary_is_refused():
    o, d = run(LONG, resistance=106.0)  # 3.1 of room, 1.8 of risk: 1.7R
    assert d is None and (o.state, o.outcome, o.reasons) == (INVALIDATED, REJECTED, ["INSUFFICIENT_REWARD"])
    assert o.transitions[-1]["available_rr"] == pytest.approx(3.1 / 1.8)
    o, d = run(LONG, params(risk={"reward_filter": False}), resistance=106.0)
    assert d is not None and d.max_price == pytest.approx(103.1)
    o, d = run(LONG, params(risk={"min_available_rr": 1.5}), resistance=106.0)
    assert d.max_price == pytest.approx((106 + 1.5 * 101.1) / 2.5), "the fill is checked again: at most 103.08"


def test_stops_outside_the_limits_and_entries_outside_the_window_or_too_far_are_refused():
    assert run(LONG, atr=0.8)[0].reasons == ["STOP_TOO_WIDE"]  # 1.82 of risk is 2.3 ATR
    assert run(LONG, params(risk={"min_stop_atr": 1.9}))[0].reasons == ["STOP_TOO_TIGHT"]
    assert run(LONG, moments={4: Moment(1, in_window=False)})[0].reasons == ["SESSION_RESTRICTED"]
    assert run(LONG, max_distance=1.4)[0].reasons == ["EXTENDED_AT_ENTRY"]  # 2.9 above is 1.45 scanner ATR


# ------------------------------------------------------------------ the lifecycle
def test_the_signal_expires_and_the_setup_times_out():
    o, _ = run(LONG, moments={2: Moment(4)})
    assert (o.state, o.reasons) == (EXPIRED, ["SIGNAL_EXPIRED"])
    o, _ = run(LONG, params(entry={"max_setup_candles": 3}))
    assert o.reasons == ["SETUP_TIMEOUT"]


def test_extended_comes_back_to_watching():
    o, _ = run([(100.4, 104.6, 100.3, 104.5), (104.5, 104.6, 101.0, 101.2)], history=HISTORY[-1:])
    assert [t["to"] for t in o.transitions] == [EXTENDED, WATCHING]


def test_the_baseline_enters_at_once_with_the_stop_beyond_the_sweep():
    o = Reversal(signal(), 1.0, ist(10, 15, day=WED))
    d = immediate(o, 100.4, ist(10, 15, day=WED), Moment(1), params(entry={"model": "immediate"}))
    assert d.stop == pytest.approx(98.9) and o.state == ENTRY_READY
    o = Reversal(signal(), 1.0, ist(10, 15, day=WED))
    assert immediate(o, 99.8, ist(10, 15, day=WED), Moment(1), params()) is None and o.reasons == ["BACK_THROUGH_LEVEL"]


# ------------------------------------------------------------------ the configuration
def saved(tmp_path, **params) -> str:
    path = tmp_path / "scanners.json"
    ScannerStore(path).save_scanner({"name": "Ranges", "kind": "consolidation", "params": params})
    return str(path)


def test_a_saved_scanner_with_a_timeframe_override_is_never_changed(tmp_path):
    store = saved(tmp_path, timeframe="1d")
    before = (tmp_path / "scanners.json").read_text()
    p = CLSRParams.parse({"scanner": {"config_ref": "Ranges", "timeframe": "1h", "store": store}})
    got = effective_scanner(p.scanner, CLSRStrategy.traded, CLSRStrategy.none_traded)
    assert got["params"]["timeframe"] == "1h" and got["saved"]["timeframe"] == "1d"
    assert (tmp_path / "scanners.json").read_text() == before


def test_settings_that_can_t_work_are_refused(tmp_path):
    store = saved(tmp_path, bullish_sweep=False, bearish_sweep=False)
    with pytest.raises(ConfigError, match="no liquidity sweeps"):
        CLSRStrategy.resolve({"scanner": {"config_ref": "Ranges", "store": store}})
    for bad, why in [({"risk": {"stop_model": "atr"}}, "stop_model"), ({"structure": {"lookback_candles": 4}}, "lookback"),
                     ({"entry": {"model": "continuation"}}, "entry.model"), ({"volume": {"alignment": "all"}}, "alignment"),
                     ({"sweep": {}}, "unknown CLSR settings")]:
        with pytest.raises(ConfigError, match=why):
            params(**bad)
    with pytest.raises(ConfigError, match="volume dominance"):
        CLSRStrategy.resolve({"scanner": {"params": {"volume_dominance": False}}, "volume": {"alignment": "aligned"}})


SCANNER = {"timeframe": "1h", "min_sessions": 4, "max_sessions": 6, "atr_period": 3, "max_efficiency": None,
           "fresh_sessions": 4, "max_distance_atr": 3, "volume_dominance": False, "volume_distribution": False}


def entry(scanner=None, execution="5m", **more) -> dict:
    return {"name": "clsr", "replay_only": True,
            "params": {"scanner": {"params": {**SCANNER, **(scanner or {})}},
                       "execution": {"timeframe": execution, "atr_period": 3}, **more}}


@pytest.mark.parametrize("pair", [("15m", "15m"), ("15m", "5m"), ("1h", "1h"), ("1h", "15m"), ("1h", "5m"),
                                  ("1d", "15m"), ("1d", "5m")])
def test_equal_and_different_timeframes(pair):
    inst = instances(entry({"timeframe": pair[0]}, pair[1]), CLSRStrategy, DEFAULT_PROFILES)[0]
    assert {r: str(t) for r, t in inst.timeframes.items()} == {"SCANNER": pair[0], "EXECUTION": pair[1]}
    assert CLSRStrategy.history_candles(inst.params)["EXECUTION"] >= 30, "swings need candles before the activation"


def test_deployments_are_independent_and_refuse_paper_and_live():
    one = instances(entry(), CLSRStrategy, DEFAULT_PROFILES)[0]
    two = instances(entry(risk={"stop_model": "sweep_extreme"}), CLSRStrategy, DEFAULT_PROFILES)[0]
    a, b = CLSRStrategy("a", [7], one.params), CLSRStrategy("b", [7], two.params)
    assert (a.p.risk.stop_model, b.p.risk.stop_model) == ("local_structure", "sweep_extreme")
    assert a.stocks is not b.stocks and a.config["strategy"] != b.config["strategy"]
    for mode in ("paper", "live"):
        with pytest.raises(ValueError, match="historical research and replays only"):
            a.configure_runtime({"run_mode": mode})
    with pytest.raises(ValueError, match="don't set timeframe"):
        replay_instance(entry(), CLSRStrategy, DEFAULT_PROFILES, "intraday", "5m")


def test_research_variants_are_fixed_in_advance():
    v = CLSRStrategy.research_variants([])
    assert set(v) == {"configured", "target_2r", "target_3r", "target_4r", "target_5r", "stop_local_structure",
                      "stop_sweep_extreme", "baseline"}
    assert set(CBCStrategy.research_variants([])) == {"configured", "target_2r", "target_3r", "target_4r",
                                                      "target_5r", "baseline"}, "CBC's are its own"


# ------------------------------------------------------------------ replays
STOCK = Instrument(7, "ABC", "NSE", InstrumentType.EQ, 1, 0.05)
DAYS = [date(2026, 12, 14), date(2026, 12, 15), WED]
# Wednesday 10:15-11:15: below the range's support (98.95) to 98.45 and back inside, with a swing high
# of 99.3 on the way up; then a close above it, an impulse to 100.05, a pullback and the trigger.
SWEEP_HOUR = [99.75, 99.5, 99.25, 99.0, 98.75, 98.5, 98.75, 99.0, 99.25, 99.0, 98.9, 99.1]
AFTER = [99.4, 99.7, 100.0, 99.8, 99.6, 100.1] + [100.1 + 0.25 * i for i in range(1, 9)]


def five_minutes(flip=False, after=AFTER) -> list[Candle]:
    """Two days of a slow wave between 99 and 103 (a 1-hour consolidation), then Wednesday."""
    path, px, step_ = [], 101.0, 0.25
    for _ in range(150):
        if not 99.0 <= px + step_ <= 103.0:
            step_ = -step_
        px += step_
        path.append(px)
    for _ in range(12):
        px += 0.25 if px < 100 else -0.25 if px > 100 else 0
        path.append(px)
    path += SWEEP_HOUR + after
    path += [path[-1]] * (225 - len(path))
    out, prev = [], 101.0
    for n, c in enumerate(path):
        t = ist(9, 15, day=DAYS[n // 75]) + timedelta(minutes=5 * (n % 75))
        o, h, l = prev, max(prev, c) + 0.05, min(prev, c) - 0.05
        row = (200 - o, 200 - l, 200 - h, 200 - c) if flip else (o, h, l, c)
        out.append(Candle(7, 5, t, *(round(x, 4) for x in row), 1000, True))
        prev = c
    return out


def replay(tmp_path, data, **more):
    inst = replay_instance(entry(**more), CLSRStrategy, DEFAULT_PROFILES, "intraday")
    db = StrategyDB(tmp_path / "replay.sqlite", "replay")
    try:
        res = run_strategy_replay(CLSRStrategy, inst, "clsr", make_cfg(), {"ABC": STOCK}, {"ABC": data}, None, WED, db)
        setups = [{**dict(r), "details": json.loads(r["details"])} for r in db.query("SELECT outcome, reasons, details FROM setups")]
    finally:
        db.close()
    return inst, res, setups


@pytest.mark.parametrize("flip", [False, True])
def test_a_replay_from_the_scanner_sweep_to_the_target(tmp_path, flip):
    _, res, setups = replay(tmp_path, five_minutes(flip))
    assert len(res.trades) == 1 and len(setups) == 1, "one opportunity, though the scanner sees the sweep each hour"
    t, d = res.trades[0], setups[0]["details"]
    assert t["direction"] == ("SELL" if flip else "BUY") and t["exit_reason"] == "TARGET"
    assert t["entry_ts"].startswith("2026-12-16T11:45"), "decided on the 11:40 candle, filled at the next open"
    assert t["entry_price"] == pytest.approx(99.9 if flip else 100.1)
    assert d["signal"]["signal"] == ("bearish_sweep" if flip else "bullish_sweep")
    assert str(d["signal"]["available_at"]).startswith("2026-12-16 11:15"), "known once the reclaim hour completed"
    assert [x["to"] for x in d["transitions"]] == [WATCHING, STRUCTURE_SHIFT, PULLBACK, ENTRY_READY, "ENTERED", "COMPLETED"]
    shift = d["transitions"][1]
    assert shift["broken_level"] == pytest.approx(100.7 if flip else 99.3)
    assert t["initial_stop"] == pytest.approx(d["decision"]["stop"], abs=1e-6)
    facts = t["details"]["signal"]
    assert facts["stop_model"] == "local_structure" and facts["available_rr"] >= 3
    assert facts["sweep_extreme"] == pytest.approx(101.55 if flip else 98.45) and facts["sweep_candles"] == 1


def test_the_execution_atr_is_of_the_execution_candles(tmp_path):
    data = five_minutes()
    _, _, setups = replay(tmp_path, data)
    dmi = WilderDMI(3)
    for c in data:
        if c.start < ist(11, 15, day=WED):
            atr = dmi.update(c.high, c.low, c.close)[3]
    d = setups[0]["details"]
    assert d["execution_atr"] == pytest.approx(atr) and d["execution_atr"] != pytest.approx(d["signal"]["scanner_atr"])


def test_the_replay_decides_only_on_what_had_happened(tmp_path):
    """Later candles that fall through the stop change the exit, not the entry."""
    crash = AFTER[:6] + [99.8, 99.5, 99.3]
    got = [replay(tmp_path / str(i), five_minutes(after=a))[1].trades[0] for i, a in enumerate((AFTER, crash))
           if (tmp_path / str(i)).mkdir() is None]
    assert [(t["entry_ts"], t["entry_price"], t["initial_stop"]) for t in got] == \
        [(got[0]["entry_ts"], got[0]["entry_price"], got[0]["initial_stop"])] * 2
    assert got[1]["exit_reason"] == "STOP_LOSS"


def test_the_research_report_breaks_the_results_down(tmp_path):
    inst, res, _ = replay(tmp_path, five_minutes())
    market = {"timeframes": inst.timeframes, "params": inst.params, "variants": {"configured": research.VARIANTS["configured"]},
              "strategy": "clsr CLSR_V1", "label": "hand-made candles", "profile": "intraday"}
    text = research.report({"configured": res}, {"configured": tmp_path}, market, tmp_path)
    data = json.loads((tmp_path / "research.json").read_text(encoding="utf-8"))
    row = data["table"][0]
    assert (row["scanner_signals"], row["trades"], row["entry_conversion"]) == (1, 1, 1.0)
    b = data["breakdowns"]
    assert b["direction"] == [{"variant": "configured", "group": "bullish sweep (long)", "opportunities": 1, "trades": 1,
                               "win_rate": 1.0, "expectancy_net_r": b["direction"][0]["expectancy_net_r"],
                               "profit_factor": None, "screening_sample": True}]
    assert b["sweep_candles"][0]["group"] == "single candle" and b["reclaim_to_shift"][0]["group"] == "1-3"
    assert b["reward_filter"][0]["rate"] == 0 and b["opposite_boundary"][0]["trades_measured"] == 1
    assert (tmp_path / "clsr_config.json").exists() and (tmp_path / "research_penetration.csv").exists()
    assert "Volume alignment" in text and "screening sample" in text
