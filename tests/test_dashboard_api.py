"""The dashboard's JSON API: filters, sorting, errors, access rules and replay jobs."""

from __future__ import annotations

import csv
import http.client
import json
import sys
import time
from datetime import datetime

import pytest

from algotrade.clock import IST, FakeClock
from algotrade.config import SessionConfig
from algotrade import dashboard
from algotrade.dashboard import MAX_BODY, Dashboard, OfflineApp, build_dashboard, check_port
from algotrade.replay_runs import ReplayJobs, RunRecord, describe, find_run, new_run_dir
from algotrade.strategies.mtf_adx import MtfAdxPullbackStrategy
from algotrade.journal import StrategyDB
from algotrade.timeframes import DEFAULT_PROFILES

from .conftest import RELIANCE, ist
from .strategy_fixtures import minute_candles, trading_days
from .test_mtf_integration import mtf_harness

EVENING = datetime(2026, 12, 16, 18, 0, tzinfo=IST)
SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


def trade(i, **kw):
    base = {"trade_id": f"T{i}", "mode": "REAL", "run_mode": "paper", "variant": "V0", "symbol": "RELIANCE",
            "trading_date": f"2026-12-{i:02d}", "exit_ts": f"2026-12-{i:02d}T11:00:00+05:30",
            "exit_reason": "STOP_LOSS", "net_pnl": float(i), "net_r": float(-i), "gross_pnl": float(i),
            "charges": 1.0, "profile": "scalping", "details": {"n": i}}
    return {**base, **kw}


class Api:
    def __init__(self, tmp_path, clock=None, command=None, config="config.toml"):
        self.h, self.strat = mtf_harness(tmp_path)
        self.base = tmp_path / "replay"
        self.jobs = ReplayJobs(self.base, config, DEFAULT_PROFILES, ["V0", "V1"], SessionConfig(),
                               clock or FakeClock(EVENING), command or SLEEPER)
        self.d = Dashboard(self.h.app, "mtf", str(tmp_path / "s.sqlite"), "paper", port=0,
                           replay_dir=self.base, jobs=self.jobs)
        self.d.start()
        self.port = self.d.server.server_address[1]

    def call(self, method, path, body=None, token=True, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        if method == "POST" and token:
            headers["X-AlgoTrade-Token"] = self.d.token
        raw = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
        c.request(method, path, raw, {k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        text = r.read()
        c.close()
        return r.status, json.loads(text) if "json" in r.headers["Content-Type"] else text

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body if body is not None else {}, **kw)

    def close(self):
        self.d.stop()
        self.h.risk_store.close()


@pytest.fixture
def api(tmp_path):
    a = Api(tmp_path)
    yield a
    a.close()


# ------------------------------------------------------------------- trades
def test_trades_are_newest_first_and_paged(api):
    for i in range(1, 8):
        api.d.db.journal_trade(trade(i))
    api.d.db.flush()
    status, r = api.get("/api/trades?limit=3")
    assert status == 200 and r["total"] == 7
    assert [t["trade_id"] for t in r["items"]] == ["T7", "T6", "T5"] and "details" not in r["items"][0]
    assert [t["trade_id"] for t in api.get("/api/trades?limit=3&offset=6")[1]["items"]] == ["T1"]
    assert [t["trade_id"] for t in api.get("/api/trades?sort=net_r&order=asc&limit=2")[1]["items"]] == ["T7", "T6"]


def test_trade_filters(api):
    for t in (trade(1), trade(2, symbol="INFY"), trade(3, variant="V1", mode="SHADOW"),
              trade(4, exit_reason="TARGET_3R"), trade(5, profile="intraday")):
        api.d.db.journal_trade(t)
    api.d.db.flush()
    for query, want in (("symbol=INFY", {"T2"}), ("mode=SHADOW", {"T3"}), ("variant=V1", {"T3"}),
                        ("exit_reason=TARGET_3R", {"T4"}), ("profile=intraday", {"T5"}),
                        ("date_from=2026-12-02&date_to=2026-12-03", {"T2", "T3"}), ("run_mode=live", set())):
        assert {t["trade_id"] for t in api.get(f"/api/trades?{query}")[1]["items"]} == want, query


@pytest.mark.parametrize("query", ["limit=x", "sort=details", "sort=net_r;DROP", "order=up", "mode=FAKE",
                                   "date_from=yesterday"])
def test_bad_trade_queries_are_400(api, query):
    status, r = api.get(f"/api/trades?{query.replace(' ', '%20')}")
    assert status == 400 and r["code"] == "BAD_REQUEST" and r["error"]


def test_trade_detail_and_not_found(api):
    api.d.db.journal_trade(trade(1))
    api.d.db.flush()
    assert api.get("/api/trades/T1")[1]["details"] == {"n": 1}
    for path in ("/api/trades/nope", "/api/nope", "/nope", "/reports/nope.csv", "/api/replays/nope",
                 "/api/replays/..%2F..", "/api/trades?run=nope"):
        status, r = api.get(path)
        assert status == 404 and r["code"] == "NOT_FOUND", path


# ------------------------------------------------------------------- access
def test_post_without_the_token_is_always_answered(api):
    """The refusal used to race with the unread body and reset the connection."""
    for _ in range(40):
        status, r = api.post(f"/api/stock/{RELIANCE.token}/disable", {"x": "y" * 5000}, token=False)
        assert status == 403 and r["code"] == "FORBIDDEN"
    assert api.strat.progress[RELIANCE.token].enabled


def test_other_hosts_are_refused(api):
    for path in ("/", "/api/session", "/api/state"):
        assert api.get(path, Host="evil.example")[0] == 403
    assert api.post("/api/replay", {}, Host="evil.example:8765")[0] == 403
    assert api.get("/api/session", Host="localhost:5173")[1]["token"] == api.d.token  # dev server proxy


def test_malformed_posts(api):
    assert api.post("/api/replay", b"{nope")[0] == 400
    assert api.post("/api/replay", [1])[0] == 400
    assert api.post("/api/watchlist/add", {"symbol": "X"})[0] == 409
    assert api.post("/api/nope", {})[0] == 404
    c = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    c.putrequest("POST", "/api/replay")
    c.putheader("X-AlgoTrade-Token", api.d.token)
    c.putheader("Content-Length", str(MAX_BODY + 1))
    c.endheaders()
    assert c.getresponse().status == 413
    c.close()


def test_health_reports_database_and_event_loop(api):
    api.h.app.latest_snapshot = api.h.app.snapshot()
    status, r = api.get("/api/health")
    assert (status, r["status"], r["database"]["ready"], r["event_loop"]["ready"]) == (200, "ok", True, True)
    api.h.clock.advance(60)
    r = api.get("/api/health")[1]
    assert r["status"] == "degraded" and not r["event_loop"]["ready"]
    api.d.db._db.execute("DROP TABLE trades")
    status, r = api.get("/api/health")
    assert status == 503 and not r["database"]["ready"]


# -------------------------------------------------------------- replay jobs
def test_start_conflict_and_cancel(api):
    body = {"source": "kite", "from": "2026-12-01", "to": "2026-12-05", "variants": ["V1"]}
    status, run = api.post("/api/replay", body)
    assert status == 202 and run["status"] == "queued" and run["data_label"] == "REAL" and run["hypothetical"]
    assert api.get("/api/health")[1]["running_replay"] == run["id"]
    assert api.post("/api/replay", body)[0] == 409
    assert api.get(f"/api/trades?run={run['id']}") == (
        409, {"error": "this replay has no results yet", "code": "NOT_READY"})
    status, r = api.post(f"/api/replays/{run['id']}/cancel")
    assert status == 200 and r["status"] == "cancelled"
    assert api.post(f"/api/replays/{run['id']}/cancel")[0] == 409
    assert api.get(f"/api/replays/{run['id']}")[1]["status"] == "cancelled"


@pytest.mark.parametrize("body", [
    {"from": "2026-12-05", "to": "2026-12-01"}, {"from": "2026-12-01"}, {"from": "2027-01-01", "to": "2027-01-02"},
    {"from": "2026-12-01", "to": "2026-12-02", "profile": "nope"},
    {"from": "2026-12-01", "to": "2026-12-02", "variants": ["--config=x"]},
    {"from": "2026-12-01", "to": "2026-12-02", "oos": 1},
    {"from": "2026-12-01", "to": "2026-12-02", "synthetic": True},
    {"from": "2026-12-01", "to": "2026-12-02", "mode": "live"},
    {"source": "csv", "csv_dir": "does/not/exist"}, {"source": "ftp"},
])
def test_bad_replay_requests_start_nothing(api, body):
    status, r = api.post("/api/replay", body)
    assert status == 400, r
    assert api.get("/api/replays")[1]["items"] == []


def test_kite_replay_is_blocked_during_market_hours(tmp_path):
    a = Api(tmp_path, clock=FakeClock(ist(11, 0)))
    try:
        status, r = a.post("/api/replay", {"from": "2026-12-01", "to": "2026-12-02"})
        assert status == 409 and "market hours" in r["error"]
    finally:
        a.close()


def test_crashed_job_is_reported_as_failed(tmp_path):
    a = Api(tmp_path, command=[sys.executable, "-c", "raise SystemExit('boom')"])
    try:
        run = a.post("/api/replay", {"from": "2026-12-01", "to": "2026-12-02"})[1]
        r = wait(a, run["id"])
        assert r["status"] == "failed" and r["error"] == "boom"
    finally:
        a.close()


def wait(a, run_id, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = a.get(f"/api/replays/{run_id}")[1]
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.1)
    raise AssertionError(f"replay did not finish: {r}")


def test_csv_replay_job_end_to_end(tmp_path):
    """The real command in a real process, on synthetic data."""
    config = tmp_path / "config.toml"
    config.write_text(f'''mode = "paper"
data_dir = '{tmp_path.as_posix()}'
[[strategies]]
name = "mtf"
class = "algotrade.strategies.mtf_adx:MtfAdxPullbackStrategy"
[strategies.params.indicators]
min_candles_2m = 220
min_candles_5m = 60
min_candles_15m = 30
''', encoding="utf-8")
    data = tmp_path / "csv"
    data.mkdir()
    with open(data / "AAA.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "open", "high", "low", "close", "volume"])
        for c in minute_candles(1, trading_days(ist(9, 0).date(), 12), seed=7, drift=0.03):
            w.writerow([c.start.isoformat(), c.open, c.high, c.low, c.close, c.volume])
    a = Api(tmp_path, command=[sys.executable, "-m", "algotrade", "replay"], config=config)
    try:
        body = {"source": "csv", "csv_dir": str(data), "synthetic": True, "variants": ["V1"], "oos": 0.5}
        status, run = a.post("/api/replay", body)
        assert status == 202
        r = wait(a, run["id"])
        assert r["status"] == "completed", r
        assert r["data_label"] == "SYNTHETIC" and r["variants"] == ["V0", "V1"] and r["summary_available"]
        assert r["progress"] == {"phase": "replay", "done": 12, "total": 12} and r["trades"] > 0
        trades = a.get(f"/api/trades?run={run['id']}")[1]
        assert trades["total"] == r["trades"] and {t["mode"] for t in trades["items"]} == {"REPLAY"}
        first = trades["items"][0]["trade_id"]
        assert a.get(f"/api/trades/{first}?run={run['id']}")[1]["details"]["hypothetical"] is True
        n = {s: sum(g["trades"] for g in r["by_variant"] if g["sample"] == s)
             for s in ("ALL", "IN_SAMPLE", "OUT_OF_SAMPLE")}
        assert n["ALL"] == n["IN_SAMPLE"] + n["OUT_OF_SAMPLE"] == r["trades"]
        assert first.encode() in a.get(f"/reports/trades.csv?run={run['id']}")[1]
        assert a.get("/api/trades")[1]["total"] == 0  # replay rows never mix into the live journal
    finally:
        a.close()


# --------------------------------------------------------------------- runs
def test_runs_get_their_own_folder_and_old_folders_are_listed(tmp_path):
    base = tmp_path / "replay"
    a, b = new_run_dir(base, "scalping", EVENING), new_run_dir(base, "scalping", EVENING)
    assert a != b
    old = tmp_path / "replay_old"
    StrategyDB(old / "replay.sqlite", "replay").close()
    assert describe("replay_old", find_run(base, "replay_old"))["status"] == "unknown"
    assert find_run(base, "../replay_old") is None


def test_a_run_that_stopped_reporting_is_interrupted(tmp_path):
    run_dir = new_run_dir(tmp_path / "replay", "scalping", EVENING)
    RunRecord(run_dir).update(status="running")
    assert describe("x", run_dir)["status"] == "running"
    meta = {"status": "running", "updated_at": "2026-01-01T00:00:00+05:30"}
    (run_dir / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    assert describe("x", run_dir)["status"] == "interrupted"


# ------------------------------------------------------- several profiles
def test_profiles_share_one_trade_count_per_stock(api):
    params = {"watchlist": [{"symbol": "NSE:RELIANCE", "enabled": True}], "db_path": api.strat.db_path,
              "shadow_enabled": False}
    other = MtfAdxPullbackStrategy("mtf:2", [RELIANCE.token], params)
    api.h.app.add_strategy(other)
    other.on_start(api.h.app.strategies.context("mtf:2"))
    api.strat._completed(RELIANCE.token)
    other._completed(RELIANCE.token)
    assert api.strat.progress[RELIANCE.token].completed == other.progress[RELIANCE.token].completed == 2
    assert other.db.load_stocks()[RELIANCE.token].completed == 2
    assert api.get("/api/session")[1]["strategies"][-1] == "mtf:2"


# ------------------------------------------------------------ performance
def test_performance_never_adds_variants_together(api):
    for t in (trade(1, net_r=2.0), trade(2, net_r=-3.0), trade(3, net_r=1.0), trade(4, variant="V1", net_r=9.0),
              trade(5, symbol="INFY", net_r=1.0)):
        api.d.db.journal_trade(t)
    api.d.db.flush()
    r = api.get("/api/performance")[1]
    assert [c["total_r"] for c in r["curve"]] == [2.0, -1.0, 0.0, 1.0]
    assert [c["drawdown_r"] for c in r["curve"]] == [0.0, -3.0, -2.0, -1.0]
    assert r["metrics"]["trades"] == 4 and r["metrics"]["sample_warning"]
    assert {g["group"]: g["trades"] for g in r["by_variant"]} == {"V0": 4, "V1": 1}
    assert {g["group"]: g["trades"] for g in r["by_symbol"]} == {"INFY": 1, "RELIANCE": 3}
    one = api.get("/api/performance?variant=V1&symbol=RELIANCE")[1]
    assert one["metrics"]["trades"] == 1 and {g["group"] for g in one["by_variant"]} == {"V0", "V1"}
    assert api.get("/api/performance?mode=SHADOW")[1]["metrics"] == {"trades": 0, "sample_warning": True}


# ----------------------------------------------------------------- config
def test_config_shows_settings_but_no_credentials(api):
    api.h.cfg.kite_api_key_env = "SECRET-PASTED-HERE"  # a likely mistake
    status, r = api.get("/api/config")
    assert status == 200 and r["mode"] == "paper" and r["session"]["square_off"] == "15:10:00"
    text = json.dumps(r)
    assert "SECRET" not in text and "kite" not in text.replace("Kite has no", "") and "token" not in text
    profiles = {p["name"]: p for p in r["profiles"]}
    assert profiles["swing"]["overnight"] and profiles["swing"]["replay_problem"] is None
    assert profiles["long-term"]["overnight"] and profiles["long-term"]["replay_problem"] is None
    assert r["variants"][0]["id"] == "V0" and not r["variants"][0]["shadow"]


# ------------------------------------------------------------------- page
def test_large_answers_are_sent_in_small_pieces(api, tmp_path, monkeypatch):
    """One large send over loopback can hang on Windows until the connection is reset."""
    from socketserver import _SocketWriter
    sizes, write = [], _SocketWriter.write
    monkeypatch.setattr(_SocketWriter, "write", lambda self, b: (sizes.append(len(b)), write(self, b))[1])
    monkeypatch.setattr(dashboard, "WEB_DIR", tmp_path / "web")
    (tmp_path / "web" / "assets").mkdir(parents=True)
    body = bytes(range(256)) * 1300 + b"end"
    (tmp_path / "web" / "assets" / "big.js").write_bytes(body)
    assert api.get("/assets/big.js") == (200, body)
    assert max(sizes) <= 16 * 1024


def test_page_and_assets(api, tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "WEB_DIR", tmp_path / "web")
    assert b"npm run build" in api.get("/")[1]
    (tmp_path / "web" / "assets").mkdir(parents=True)
    (tmp_path / "web" / "index.html").write_text("<p>app</p>", encoding="utf-8")
    (tmp_path / "web" / "assets" / "a.js").write_text("1", encoding="utf-8")
    (tmp_path / "web" / "assets" / "a.env").write_text("x", encoding="utf-8")
    assert api.get("/")[1] == b"<p>app</p>" and api.get("/assets/a.js") == (200, b"1")
    for path in ("/assets/..%2Findex.html", "/assets/a.env", "/assets/nope.js", "/assets"):
        assert api.get(path)[0] == 404, path


# ---------------------------------------------------------------- offline
def test_offline_dashboard_shows_results_but_takes_no_commands(api, tmp_path):
    cfg = api.h.cfg
    cfg.dashboard_port = 0
    cfg.data_dir = str(tmp_path / "offline")
    d = build_dashboard(OfflineApp(cfg), cfg, "config.toml", trading=False)
    d.server.server_close()
    try:
        assert d.health()[0]["status"] == "ok" and d.session()["trading"] is False
        assert d.state()["trading"] is False and d.config()["mode"] == "paper"
        with pytest.raises(dashboard.ApiError, match="not running"):
            d.post(["stock", "1", "enable"], {})
    finally:
        d.db.close()


def test_a_second_dashboard_on_the_port_is_refused(api):
    with pytest.raises(SystemExit, match="in use"):
        check_port(api.port)


def test_alerts_carry_a_time(api):
    from algotrade.alerts import Alert, Level
    api.h.app.alerter.send(Alert(Level.INFO, "hello"))
    last = api.h.app.snapshot()["alerts"][-1]
    assert last["title"] == "hello" and last["at"] == api.h.clock.now().isoformat(timespec="seconds")


def test_config_shows_the_entry_rules_of_each_profile(api):
    params = api.h.cfg.strategies[0]["params"] if api.h.cfg.strategies else None
    if params is None:
        api.h.cfg.strategies = [{"name": "m", "class": "algotrade.strategies.mtf_adx:MtfAdxPullbackStrategy", "params": {}}]
        params = api.h.cfg.strategies[0]["params"]
    params["per_profile"] = {"long-term": {"setup_valid_candles": 5, "filters": {"g_min_reward_r": 2.0}}}
    status, r = api.get("/api/config")
    profiles = {p["name"]: p for p in r["profiles"]}
    assert status == 200 and profiles["long-term"]["changes"] == {"filters.g_min_reward_r": 2.0}
    assert profiles["long-term"]["entry_rules"] == {"first_entry": "09:30", "last_entry": "14:45",
                                                    "setup_valid_candles": 5, "setup_low_invalidates": True}
    assert profiles["scalping"]["entry_rules"]["setup_valid_candles"] == 1 and profiles["scalping"]["changes"] == {}
