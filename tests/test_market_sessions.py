"""Market sessions: classification, the entry filter, labels, and the comparison.
Hand-made or synthetic prices only; nothing here says anything about profit."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from algotrade import __main__, reports, session_report
from algotrade.app import plan_strategies
from algotrade.clock import IST
from algotrade.config import ConfigError, config_from_dict, load_config
from algotrade.dashboard import OfflineApp, build_dashboard
from algotrade.execution.engine import PosState
from algotrade.journal import StrategyDB
from algotrade.market_sessions import MarketSessions, MarketSessionsConfig
from algotrade.models import Direction
from algotrade.strategy.stops import FixedStop, Target
from algotrade.timeframes import DEFAULT_PROFILES

from .conftest import RELIANCE, Harness, Scripted, ist, make_cfg
from .mtf_fixtures import TOK, FakeView, make_setup, shadow_runner, trigger_entry
from .strategy_fixtures import minute_candles, trading_days
from .test_strategy_replay import THU, WED, Planned, PlannedTicks, bars, buy, replay

S = MarketSessions()
OPENING = S.gate(frozenset(["opening"]))
UP = Direction.BULLISH


# ------------------------------------------------------------------ classification
@pytest.mark.parametrize("at, name", [
    ((9, 14, 59), "outside"), ((9, 15), "opening"), ((10, 59, 59), "opening"), ((11, 0), "mid"), ((12, 29, 59), "mid"),
    ((12, 30), "closing"), ((15, 29, 59), "closing"), ((15, 30), "outside"), ((0, 0), "outside")])
def test_a_session_includes_its_start_and_excludes_its_end(at, name):
    assert S.name_at(ist(*at)) == name
    assert (S.at(ist(*at)) is None) == (name == "outside")


def test_microseconds_before_the_boundary_are_still_the_old_session():
    assert S.name_at(ist(11, 0) - timedelta(microseconds=1)) == "opening"


def test_timestamps_of_other_timezones_are_converted():
    assert S.name_at(datetime(2026, 12, 16, 5, 29, 59, tzinfo=timezone.utc)) == "opening"
    assert S.name_at(datetime(2026, 12, 16, 5, 30, tzinfo=timezone.utc)) == "mid"  # 11:00 IST
    assert S.name_at(datetime(2026, 12, 16, 0, 30, tzinfo=timezone(timedelta(hours=-5)))) == "mid"
    assert S.name_at(datetime(2026, 12, 16, 11, 0)) == "mid", "without a timezone it is IST, as from Kite"


def test_start_and_end_of_a_session():
    assert S.bounds("mid", WED) == (datetime(2026, 12, 16, 11, 0, tzinfo=IST), datetime(2026, 12, 16, 12, 30, tzinfo=IST))
    assert [(s.name, s.hours) for s in S.sessions] == [("opening", 1.75), ("mid", 1.5), ("closing", 3)]


# ------------------------------------------------------------------ configuration
def cfg(sessions=None, strategies=(), **kw):
    raw = {**({"sessions": sessions} if sessions is not None else {}), **kw}
    return config_from_dict({"market_sessions": raw, "strategies": list(strategies)})


def test_own_sessions_replace_the_default_ones():
    c = cfg({"late": {"start": "14:00", "end": "15:30"}, "early": {"start": "09:15", "end": "10:00"}}).sessions()
    assert c.names == ["early", "late"]
    assert c.name_at(ist(12, 0)) == "outside"


@pytest.mark.parametrize("sessions, message", [
    ({"a": {"start": "09:15", "end": "11:00"}, "b": {"start": "10:59", "end": "12:00"}}, "overlap"),
    ({"a": {"start": "11:00", "end": "11:00"}}, "before end"), ({"a": {"start": "12:00", "end": "11:00"}}, "before end"),
    ({"a": {"start": "9:15", "end": "11:00"}}, "HH:MM"), ({"a": {"start": "09:15", "end": "25:00"}}, "HH:MM"),
    ({"a": {"start": "09:15"}}, "start and end"), ({"a": {"start": "09:15", "end": "11:00", "x": 1}}, "start and end"),
    ({"a": {"start": "08:00", "end": "11:00"}}, "market hours"), ({"a": {"start": "15:00", "end": "16:00"}}, "market hours"),
    ({}, "at least one"), ({"outside": {"start": "09:15", "end": "11:00"}}, "name"), ({"all": {"start": "09:15", "end": "11:00"}}, "name")])
def test_wrong_sessions_are_refused(sessions, message):
    with pytest.raises(ConfigError, match=message):
        cfg(sessions)


def test_other_wrong_settings_are_refused():
    with pytest.raises(ConfigError, match="timezone"):
        cfg(timezone="UTC")
    with pytest.raises(ConfigError, match="true or false"):
        cfg(enabled="yes")
    with pytest.raises(ConfigError, match="Unknown config key"):
        cfg(enable=True)


def entry(allowed=None, profiles=("intraday",)):
    return {"name": "x", "class": "strategies.x:X", "params": {"profiles": list(profiles)},
            **({} if allowed is None else {"allowed_sessions": allowed})}


@pytest.mark.parametrize("allowed, profiles, message", [
    (["noon"], ["intraday"], "unknown sessions"), ("opening", ["intraday"], "list of session names"),
    ({"intraday": ["noon"]}, ["intraday"], "unknown sessions"), ({"daytrade": ["mid"]}, ["intraday"], "unknown trading profiles"),
    (["opening"], ["swing"], "only for scalping and intraday")])
def test_wrong_allowed_sessions_are_refused(allowed, profiles, message):
    with pytest.raises(ConfigError, match=message):
        cfg(strategies=[entry(allowed, profiles)])


def test_which_sessions_a_strategy_may_use():
    intraday, swing = DEFAULT_PROFILES["intraday"], DEFAULT_PROFILES["swing"]
    assert S.allowed(entry(), intraday) is None, "missing: no restriction"
    assert S.allowed(entry([]), intraday) == frozenset()
    assert S.allowed(entry(["opening", "closing"]), intraday) == {"opening", "closing"}
    assert S.allowed(entry(["opening"]), swing) is None, "a list never restricts overnight profiles"
    explicit = entry({"swing": ["opening"]}, ["intraday", "swing"])
    assert S.allowed(explicit, swing) == {"opening"} and S.allowed(explicit, intraday) is None


def test_the_gate():
    assert OPENING.blocked(ist(10, 59, 59)) == "" and OPENING.blocked(ist(11, 0)) == "session not allowed: mid"
    assert S.gate(frozenset()).blocked(ist(10, 0)) == "session not allowed: opening"
    assert S.gate(None).blocked(ist(16, 0)) == "", "no restriction at all, as before sessions existed"
    off = MarketSessions(MarketSessionsConfig(enabled=False)).gate(frozenset())
    assert off.blocked(ist(10, 0)) == off.expired(ist(10, 0)) == ""
    keep = MarketSessions(MarketSessionsConfig(cancel_unfilled_entries=False)).gate(frozenset(["opening"]))
    assert keep.blocked(ist(11, 0)) and not keep.expired(ist(11, 0))


# ------------------------------------------------------------------ paper trading
class Paper(Harness):
    def __init__(self, tmp_path, start, allowed=("opening",), **cfg_over):
        super().__init__(tmp_path, make_cfg(**cfg_over), start=start)
        self.db = self.app.journal = StrategyDB(tmp_path / "strategy.sqlite", "paper")
        self.s = Scripted("sessions", [RELIANCE.token])
        ms = self.app.market_sessions
        self.app.add_strategy(self.s, gate=ms.gate(None if allowed is None else frozenset(allowed)))

    def enter(self, stop=10, **kw):
        ctx = self.app.strategies.context("sessions")
        return ctx.submit(ctx.signal(RELIANCE.token, UP, FixedStop(points=stop), key_anchor=ctx.now(), **kw))

    def rejected(self):
        self.db.flush()
        return self.db.query("SELECT * FROM rejected_signals")


def test_entries_only_in_allowed_sessions_and_the_rejection_is_recorded(tmp_path):
    h = Paper(tmp_path, ist(11, 0))
    h.tick(RELIANCE, 2500)
    assert h.enter() == (False, "session not allowed: mid")
    (r,) = h.rejected()
    assert (r["strategy"], r["session"], r["signal_session"], r["direction"], r["price"]) == ("sessions", "mid", "mid", "BULLISH", 2500)
    assert not h.engine.active()


@pytest.mark.parametrize("allowed, at, ok", [
    (None, (11, 0), True), ([], (10, 0), False), (["mid", "closing"], (12, 30), True), (["mid"], (12, 30), False)])
def test_missing_empty_and_several_allowed_sessions(tmp_path, allowed, at, ok):
    h = Paper(tmp_path, ist(*at), allowed)
    h.tick(RELIANCE, 2500)
    assert h.enter()[0] is ok


def test_the_filter_can_be_switched_off_for_everybody(tmp_path):
    h = Paper(tmp_path, ist(11, 0), [], market_sessions={"enabled": False})
    h.tick(RELIANCE, 2500)
    assert h.enter()[0]


def test_an_old_signal_is_judged_when_the_order_would_go_out(tmp_path):
    h = Paper(tmp_path, ist(10, 59, 58))
    h.tick(RELIANCE, 2500)
    ctx = h.app.strategies.context("sessions")
    sig = ctx.signal(RELIANCE.token, UP, FixedStop(points=10))
    h.tick(RELIANCE, 2500, advance=3)
    assert ctx.submit(sig) == (False, "session not allowed: mid")
    (r,) = h.rejected()
    assert (r["signal_session"], r["session"]) == ("opening", "mid")


@pytest.mark.parametrize("allowed, cancel, left", [(["opening"], True, 0), (["opening", "mid"], True, 1), (["opening"], False, 1)])
def test_a_waiting_entry_order_is_cancelled_when_its_session_ends(tmp_path, allowed, cancel, left):
    h = Paper(tmp_path, ist(10, 59, 50), allowed, market_sessions={"cancel_unfilled_entries": cancel})
    h.tick(RELIANCE, 2500)
    assert h.enter(stop=100, limit_price=2450.0, entry_timeout_s=600)[0]
    h.tick(RELIANCE, 2500, advance=8)
    assert len(h.engine.active()) == 1, "10:59:58"
    for _ in range(4):
        h.tick(RELIANCE, 2500, advance=1)
    assert len(h.engine.active()) == left
    assert len(h.rejected()) == 1 - left
    h.tick(RELIANCE, 2449, advance=1)
    assert [p.state for p in h.engine.active()] == [PosState.OPEN] * left


def test_an_open_position_is_managed_in_a_closed_session(tmp_path):
    h = Paper(tmp_path, ist(10, 59, 50))
    h.tick(RELIANCE, 2500)
    h.enter()
    h.tick(RELIANCE, 2500, advance=1)
    (p,) = h.engine.active()
    h.tick(RELIANCE, 2501, advance=60)
    assert p.state is PosState.OPEN and p.live_exit.protective, "the end of a session closes nothing"
    h.tick(RELIANCE, 2489, advance=5)
    assert p.state is PosState.CLOSED and p.exit_reason == "STOP"
    h.db.flush()
    (t,) = h.db.query("SELECT * FROM trades")
    assert (t["signal_session"], t["entry_session"], t["exit_session"]) == ("opening", "opening", "mid")


def test_shadow_trades_obey_the_filter_too():
    view, runner = FakeView(), shadow_runner()
    runner.exec.gate = S.gate(frozenset(["closing"]))
    make_setup(runner, view)
    trigger_entry(runner, view)
    assert runner.st(TOK).phase == "IDLE" and runner.exec.state(TOK) is None
    runner.exec.gate = S.gate(None)


# ------------------------------------------------------------------ replay
def test_replay_enters_only_in_allowed_sessions():
    plan = {"10:30": buy(), "11:30": buy(), "13:00": buy(target=Target(points=2))}
    prices = bars({"10:40": (100, 100, 97, 100), "11:40": (100, 100, 97, 100), "13:05": (100, 103, 100, 103)})
    everything = replay(plan, prices)
    assert [t["entry_session"] for t in everything.trades] == ["opening", "mid", "closing"]
    only = replay(plan, prices, gate=OPENING)
    assert only.trades == everything.trades[:1]
    assert only.rejections == {"session not allowed: mid": 1, "session not allowed: closing": 1}
    assert only.by_session == {"opening": {"signals": 1, "rejected": 0, "session_blocked": 0},
                               "mid": {"signals": 1, "rejected": 1, "session_blocked": 1},
                               "closing": {"signals": 1, "rejected": 1, "session_blocked": 1}}
    nothing = replay(plan, prices, gate=S.gate(frozenset()))
    assert not nothing.trades and nothing.signals == 3


def test_replay_signal_in_an_allowed_session_that_would_fill_in_a_closed_one():
    waits = {"10:58": buy(limit_price=99.0, entry_timeout_s=600)}
    prices = bars({"11:01": (99, 99, 98.5, 99)})
    res = replay(waits, prices)
    assert [(t["signal_session"], t["entry_session"]) for t in res.trades] == [("opening", "mid")]
    res = replay(waits, prices, gate=OPENING)
    assert not res.trades and res.rejections == {"session not allowed: mid, order cancelled": 1}
    assert res.by_session["opening"] == {"signals": 1, "rejected": 1, "session_blocked": 1}


def test_replay_stop_and_square_off_in_closed_sessions():
    res = replay({"10:30": buy()}, bars({"11:30": (100, 100, 97, 98)}), gate=OPENING)
    assert [(t["exit_reason"], t["entry_session"], t["exit_session"]) for t in res.trades] == [("STOP_LOSS", "opening", "mid")]
    res = replay({"10:30": buy()}, bars(), gate=OPENING)
    assert [(t["exit_reason"], t["exit_session"]) for t in res.trades] == [("SQUARE_OFF", "closing")]
    assert res.trades[0]["exit_ts"][11:16] == "15:10"


def test_the_last_second_of_a_session_still_counts():
    res = replay({"10:59:59": buy(), "11:00:00": buy()}, bars(), klass=PlannedTicks, gate=OPENING)
    assert [t["entry_ts"][11:19] for t in res.trades] == ["10:59:59"]


def test_indicators_and_candles_go_on_in_closed_sessions():
    def seen(gate):
        out = []

        class Sma(Planned):
            def on_candle(self, ctx, candle):
                last = ctx.candles(candle.token, "EXECUTION")[-20:]
                out.append((candle.start, sum(c.close for c in last) / len(last)))

        replay({}, minute_candles(7, [WED], vol=0.5, seed=3), klass=Sma, gate=gate)
        return out

    assert seen(S.gate(None)) == seen(OPENING) and len(seen(OPENING)) > 300


def test_bars_that_contain_a_boundary_are_refused():
    OPENING.check_bars(15)
    S.gate(None).check_bars(60)
    with pytest.raises(ValueError, match="60-minute bars contain a session boundary"):
        OPENING.check_bars(60)
    available = (1, 3, 5, 10, 15, 30, 60)
    assert [S.replay_bar(m, available) for m in (1, 5, 10, 15, 30, 60)] == [1, 5, 5, 15, 15, 15]


# ------------------------------------------------------------------ journal
def test_older_journals_still_open(tmp_path):
    path = tmp_path / "old.sqlite"
    db = StrategyDB(path, "paper")
    db.close()
    con = sqlite3.connect(path)
    for c in ("signal_session", "entry_session", "exit_session"):
        con.execute(f"ALTER TABLE trades DROP COLUMN {c}")
    con.execute("DROP TABLE rejected_signals")
    con.execute("INSERT INTO trades(trade_id, strategy_id, variant, mode, run_mode, symbol, trading_date, entry_ts, exit_ts, net_pnl, "
                "gross_pnl, charges) VALUES('t','S','V0','REAL','paper','ABC','2026-12-01','2026-12-01T10:00:00+05:30',"
                "'2026-12-01T10:10:00+05:30',1,2,1)")
    con.commit()
    old = SimpleNamespace(query=lambda sql, args=(): [dict(zip([d[0] for d in c.description], r)) for c in [con.execute(sql, args)] for r in c])
    assert [g["group"] for g in reports.performance(old, {}, "V0")["by_session"]] == ["not recorded"], "read without the columns"
    con.close()
    db = StrategyDB(path, "paper")
    (t,) = reports.load_rows(db)
    assert t["entry_session"] is None and t["net_pnl"] == 1
    assert [g["group"] for g in reports.build([t], "by_session")] == [("REAL", "not recorded")]
    db.close()


# ------------------------------------------------------------------ comparison
def row(day, session, net_r, sample="IN_SAMPLE", **kw):
    at = {"opening": "10:00", "mid": "11:30", "closing": "13:00"}[session]
    return {"variant": "V0", "mode": "REPLAY", "trading_date": day.isoformat(), "entry_session": session, "sample": sample,
            "entry_ts": f"{day}T{at}:00+05:30", "exit_ts": f"{day}T{at}:30+05:30", "net_r": net_r, "gross_r": net_r,
            "net_pnl": net_r * 10, "gross_pnl": net_r * 10 + 1, "charges": 1, "duration_s": 30, "mfe_r": 1, "mae_r": -1,
            "details": {"target_rr": 2}, **kw}


def result(rows, days, by_session=None):
    return SimpleNamespace(trades=rows, days=days, in_sample_end=None, by_session=by_session or {})


def test_metrics_per_session():
    days = [WED, THU]
    rows = [row(WED, "opening", 2), row(WED, "opening", -1), row(THU, "opening", -1), row(THU, "closing", 1)]
    counts = {"opening": {"signals": 5, "rejected": 2, "session_blocked": 0}, "closing": {"signals": 1, "rejected": 0, "session_blocked": 0}}
    runs = {"all": result(rows, days, counts), "opening": result(rows[:3], days, counts), "mid": result([], days),
            "closing": result(rows[3:], days)}
    c = session_report.compare(runs, S)
    by = {s["session"]: s for s in c["attribution"]}
    o = by["opening"]
    assert (o["trades"], o["wins"], o["losses"], o["signals"], o["rejected"]) == (3, 1, 2, 5, 2)
    assert (o["net_pnl"], o["gross_pnl"], o["charges"], o["avg_win_rs"], o["avg_loss_rs"]) == (0, 3, 3, 20, -10)
    assert (o["realized_rr"], o["profit_factor"], o["expectancy_net_r"], o["max_drawdown_r"]) == (2, 1, 0, 2)
    assert (o["max_consecutive_losses"], o["avg_duration_s"], o["avg_trades_per_day"]) == (2, 30, 1.5)
    assert by["closing"]["net_per_hour"] == pytest.approx(10 / (3 * 2), abs=1e-4) and by["all"]["signals"] == 6
    assert by["mid"]["trades"] == 0 and by["mid"]["signals"] == 0 and "win_rate" not in by["mid"]
    assert c["target_rr"] == "1:2", "what the strategy aims for, apart from the realised 2.0"
    assert {f["expectancy"] for f in c["findings"]} == {"TOO_FEW_TRADES"} and "Too few trades" in c["conclusion"]
    text = session_report.markdown(c)
    assert "| Win rate | 50.0% | 33.3% | – | 100.0% |" in text and "too few to judge" in text


def test_findings_follow_the_numbers():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(80)]
    wave = lambda i, mean: mean + (0.5 if i % 2 else -0.5)
    opening = [row(d, "opening", wave(i, 0.6)) for i, d in enumerate(days)]
    closing = [row(d, "closing", wave(i, -0.6)) for i, d in enumerate(days)]
    mid = [row(d, "mid", wave(i, 0.0)) for i, d in enumerate(days)]
    runs = {"all": result(opening + mid + closing, days), "opening": result(opening, days), "mid": result(mid, days),
            "closing": result(closing, days)}
    c = session_report.compare(runs, S)
    f = {x["session"]: x for x in c["findings"]}
    assert {k: x["expectancy"] for k, x in f.items()} == {"opening": "POSITIVE", "mid": "UNCLEAR", "closing": "NEGATIVE"}
    assert f["opening"]["risk_adjusted_better"] and not f["closing"]["risk_adjusted_better"] and f["closing"]["excessive_losses"]
    assert f["opening"]["differs_from_rest"] and not f["mid"]["differs_from_rest"]
    assert (f["opening"]["positive_periods"], f["closing"]["positive_periods"]) == (4, 0) and f["opening"]["consistent"]
    assert "check it on days not used here" in c["conclusion"]
    assert "opening (better), closing (worse)" in c["conclusion"]


def test_sessions_are_compared_by_their_own_replays():
    """With one trade a day the replay of all sessions may have none after the opening."""
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(80)]
    own = {name: [row(d, name, mean + (0.5 if i % 2 else -0.5)) for i, d in enumerate(days)]
           for name, mean in (("opening", -0.2), ("mid", -0.2), ("closing", -0.9))}
    c = session_report.compare({"all": result(own["opening"], days), **{k: result(v, days) for k, v in own.items()}}, S)
    f = {x["session"]: x for x in c["findings"]}
    assert f["closing"]["difference"]["value"] == pytest.approx(-0.7) and f["closing"]["differs_from_rest"]
    assert "worse than the other sessions on their own" in " ".join(f["closing"]["notes"])
    assert not any(x["risk_adjusted_better"] for x in f.values()) and "closing (worse)" in c["conclusion"]


def test_the_interval_counts_days_not_trades():
    """Ten copies of each day's trade are no new information."""
    one = [row(date(2026, 1, 1) + timedelta(days=i), "mid", (-1) ** i + 0.1 * i) for i in range(40)]
    assert session_report.expectancy_interval(one * 10) == pytest.approx(session_report.expectancy_interval(one))


def test_closing_the_journal_waits_for_every_row(tmp_path):
    """A replay of a year can have more rows waiting than the disk saves in a few seconds."""
    db = StrategyDB(tmp_path / "x.sqlite", "replay")

    def reject(i, price=1.0):
        db.record_rejected_signal(strategy="s", profile="intraday", token=i, symbol="ABC", ts=ist(10, 0),
                                  signal_ts=None, direction="BUY", price=price, reason="r")

    db._lock.acquire()  # a disk that is busy for longer than one wait
    threading.Timer(1.5, db._lock.release).start()
    for i in range(3000):
        reject(i, object() if i == 700 else 1.0)  # a row that can't be saved must not take others with it
    db.close()
    con = sqlite3.connect(tmp_path / "x.sqlite")
    assert con.execute("SELECT count(*), count(DISTINCT token) FROM rejected_signals").fetchone() == (2999, 2999)
    con.close()


CONFIG = """
mode = "paper"
data_dir = "{data}"
[[strategies]]
name = "traffic_light"
class = "algotrade.strategies.traffic_light:TrafficLightStrategy"
symbols = ["NSE:ABC"]
allowed_sessions = ["opening"]
[strategies.params]
profiles = ["intraday"]
timeframe = "1m"
max_trades_per_day = 0
max_consecutive_losses = 0
"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "config.toml").write_text(CONFIG.format(data=(tmp_path / "data").as_posix()), encoding="utf-8")
    (tmp_path / "csv").mkdir()
    rows = [f"{c.start.isoformat()},{c.open},{c.high},{c.low},{c.close},{c.volume}"
            for c in minute_candles(1, trading_days(THU, 4), vol=0.6, seed=11)]
    (tmp_path / "csv" / "ABC.csv").write_text("date,open,high,low,close,volume\n" + "\n".join(rows))

    def run(name, *args):
        out = tmp_path / "data" / "replay" / name
        __main__.main(["replay", "--config", str(tmp_path / "config.toml"), "--csv-dir", str(tmp_path / "csv"),
                       "--synthetic", "--out", str(out), *args])
        return out
    run.root = tmp_path
    return run


def trades(folder):
    con = sqlite3.connect(folder / "replay.sqlite")
    return con.execute("SELECT entry_ts, exit_ts, net_pnl, entry_session FROM trades ORDER BY entry_ts").fetchall()


def test_independent_session_replays(project, capsys):
    plain = project("plain")
    assert {t[3] for t in trades(plain)} == {"opening"}, "the config's allowed_sessions"
    assert json.loads((plain / "run.json").read_text())["allowed_sessions"] == ["opening"]
    out = project("compared", "--compare-sessions")
    c = json.loads((out / "sessions.json").read_text(encoding="utf-8"))
    everything = trades(out)
    assert {t[3] for t in everything} == {"opening", "mid", "closing"}, "a comparison opens every session"
    for name in S.names:
        mine = trades(out / f"session-{name}")
        assert {t[3] for t in mine} == {name}
        stats = {(k, s["session"]): s for k in ("independent", "attribution") for s in c[k] if s["sample"] == "ALL"}
        assert stats["independent", name]["trades"] == len(mine)
        assert stats["attribution", name]["trades"] == sum(t[3] == name for t in everything)
        s = stats["independent", name]
        assert s["signals"] == s["trades"] + s["rejected"]
    assert trades(out / "session-opening") == trades(plain), "the same strategy and data, so the same trades"
    assert "## Market sessions" in (out / "summary.md").read_text(encoding="utf-8")
    assert (out / "session_comparison.csv").read_text(encoding="utf-8").count("\n") == 2 * 3 * 4 + 1
    assert "Each session on its own" in capsys.readouterr().out

    config = load_config(project.root / "config.toml")
    assert [p.entry["name"] for p in plan_strategies(config)] == ["traffic_light"]
    d = build_dashboard(OfflineApp(config), config, str(project.root / "config.toml"), trading=False, port=0)
    try:
        assert d.replay("compared")["session_comparison"] == c and d.replay("plain")["session_comparison"] is None
        assert {r["id"] for r in d.replays()} == {"plain", "compared"}, "the runs per session aren't listed on their own"
        assert [g["group"] for g in d.performance({"run": "compared"})["by_session"]] == S.names
        shown = d.config()
        assert shown["strategies"][0]["allowed_sessions"] == {"scalping": ["opening"], "intraday": ["opening"], "swing": None, "long-term": None}
        assert shown["market_sessions"]["sessions"][1] == {"name": "mid", "start": "11:00", "end": "12:30"}
        args, _ = d.jobs._parse({"source": "kite", "from": "2026-12-01", "to": "2026-12-02", "compare_sessions": True})
        assert "--compare-sessions" in args
        with pytest.raises(ValueError, match="compare_sessions"):
            d.jobs._parse({"source": "kite", "from": "2026-12-01", "to": "2026-12-02", "compare_sessions": 1})
    finally:
        d.server.server_close()
        d.db.close()


def test_mtf_adx_signals_are_counted_per_session(tmp_path):
    """The other replay: blocked setups are recorded, and a filter never adds trades."""
    from algotrade.replay import run_replay
    from algotrade.strategies.mtf_adx.params import StrategyParams

    data = lambda: {"ABC": minute_candles(1, trading_days(THU, 25), vol=0.3, seed=6)}

    def run(gate, name):
        db = StrategyDB(tmp_path / name, "replay")
        try:
            return run_replay(data(), StrategyParams(), [], db=db, gate=gate), db.query(
                "SELECT reasons FROM setups WHERE reasons LIKE '%SESSION_NOT_ALLOWED%'")
        finally:
            db.close()

    everything, none = run(S.gate(None), "a")
    blocked, recorded = run(S.gate(frozenset()), "b")
    total = {k: sum(c[k] for c in everything.by_session.values()) for k in ("signals", "rejected")}
    assert total["signals"] == everything.signals and total["signals"] - total["rejected"] == len(everything.trades)
    assert not none and not blocked.trades and blocked.signals == everything.signals
    assert everything.trades and recorded
    assert blocked.rejections["the market session was not allowed"] == len(recorded)
