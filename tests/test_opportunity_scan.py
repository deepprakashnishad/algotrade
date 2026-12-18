"""Scans started from the dashboard, with a pretend Kite and made-up prices."""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from algotrade import opportunity as op
from algotrade.clock import IST, FakeClock
from algotrade.config import AppConfig
from algotrade.dashboard import OfflineApp, build_dashboard
from algotrade.marketdata.kite_feed import HistoricalLoader
from algotrade.opportunity_scan import KitePrices, ScanBusy, ScanError, Scanner, STUDIED, symbols_from

from .test_dashboard_api import Api
from .test_opportunity import INDEX, LAST, STOCK

TODAY = date.fromisoformat(LAST)
NOON = datetime(TODAY.year, TODAY.month, TODAY.day, 12, 0, tzinfo=IST)


class FakeKite:
    """Answers like Kite: also with the candle that is still forming."""

    def __init__(self, clock):
        self.clock, self.asked, self.error, self.gate = clock, [], None, None
        self.factor, self.broken = 1, {}  # price adjustment; token -> errors still to come

    def instruments(self, exchange):
        if exchange == "NFO":
            return [{"name": n, "segment": s} for n, s in (("AAA", "NFO-FUT"), ("BBB", "NFO-FUT"), ("NIFTY", "NFO-FUT"),
                                                           ("AAA", "NFO-OPT"), ("DELISTED", "NFO-FUT"))]
        return [{"instrument_token": i, "tradingsymbol": s, "exchange": exchange, "segment": "INDICES" if i == 1 else "NSE",
                 "instrument_type": "EQ", "lot_size": 1, "tick_size": 0.05, "name": s, "expiry": "", "strike": 0}
                for i, s in enumerate(("NIFTY 50", "AAA", "BBB", "CASHONLY"), 1)]

    def historical_data(self, token, start, end, interval):
        if self.gate:
            self.gate.wait(10)
        if self.error:
            raise self.error
        if self.broken.get(token):
            self.broken[token] -= 1
            raise OSError("dropped")
        assert interval == "15minute"
        self.asked.append((token, start, end))
        out = []
        for d, day in (INDEX if token == 1 else STOCK).items():
            for q, c in day.items():
                at = datetime.fromisoformat(d).replace(hour=9, minute=15, tzinfo=IST) + timedelta(minutes=15 * q)
                if start <= at <= min(end, self.clock.now()):
                    out.append(dict(zip(("open", "high", "low", "close", "volume"), (*(x * self.factor for x in c[:4]), c[4])), date=at))
        return out


@pytest.fixture
def kite(monkeypatch, tmp_path):
    monkeypatch.setattr("algotrade.opportunity_scan.PAUSE", 0)
    monkeypatch.setattr("algotrade.opportunity_scan.sleep", lambda s: None)
    k = FakeKite(FakeClock(NOON))
    k.cfg = AppConfig(data_dir=str(tmp_path / "data"))
    return k


def scanner(kite) -> Scanner:
    prices = KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    return Scanner(prices, kite.clock, lambda: ["NSE:AAA", "NSE:NIFTY 50"])


def finished(s: Scanner) -> dict:
    for _ in range(500):
        if not s.running():
            return s.state()
        time.sleep(.02)
    raise AssertionError("the scan did not finish")


def test_scan_covers_the_times_that_have_passed_and_equals_a_direct_reading(kite):
    s = scanner(kite)
    assert s.state()["status"] == "idle" and s.start({"symbols": ["AAA"]})["status"] == "running"
    state = finished(s)
    assert state["status"] == "done", state["error"]
    r = state["result"]
    assert r["date"] == LAST and [m["at"] for m in r["moments"]] == ["09:45", "11:15"]
    [row] = r["moments"][1]["readings"]
    want = op.observe("AAA", STOCK, INDEX, "11:15")[-1]
    assert (row["symbol"], row["chance"], row["usual"], row["conditions"]) == ("AAA", want.chance, want.usual, want.conditions)
    assert row["moved"] is None  # the day isn't over
    assert not any("side" in k or "direction" in k for k in row)
    assert state["available"] == {"date": LAST, "at": "11:15"} and state["lists"] == {"watchlist": ["AAA"], "studied": list(STUDIED)}


def test_without_a_list_every_stock_with_futures_is_scanned(kite):
    s = scanner(kite)
    s.start({})
    r = finished(s)["result"]
    assert sorted(x["symbol"] for x in r["moments"][0]["readings"]) == ["AAA", "BBB"] and r["stocks"] == 2 and r["failed"] == []


def test_history_is_downloaded_once_even_after_a_restart(kite):
    s = scanner(kite)
    s.start({})
    first = finished(s)["result"]
    asked = len(kite.asked)
    kite.clock.advance(hours=2)
    s = scanner(kite)  # a new process
    s.start({})
    r = finished(s)["result"]
    assert [m["at"] for m in r["moments"]] == list(op.TIMES) and r["moments"][:2] == first["moments"]
    again, yesterday = kite.asked[asked:], date.fromisoformat(list(STOCK)[-2])
    assert len(again) == 3 < asked and all(start.date() == yesterday for _, start, _ in again)
    assert not list((Path(kite.cfg.data_dir) / "history-15m").glob("*.tmp"))


def test_history_is_loaded_again_when_prices_were_adjusted(kite):
    s = scanner(kite)
    s.start({"symbols": ["AAA"]})
    before = finished(s)["result"]["moments"]
    kite.factor = .5  # a split: Kite halves all past prices
    s.start({"symbols": ["AAA"]})
    after = finished(s)["result"]["moments"]
    assert [m["readings"][0]["conditions"] for m in after] == [m["readings"][0]["conditions"] for m in before]
    assert after[1]["readings"][0]["usual"] == pytest.approx(before[1]["readings"][0]["usual"])


def test_damaged_history_is_replaced(kite):
    s = scanner(kite)
    s.start({"symbols": ["AAA"]})
    want = finished(s)["result"]["moments"]
    (Path(kite.cfg.data_dir) / "history-15m" / "AAA.json.gz").write_bytes(b"broken")
    s.start({"symbols": ["AAA"]})
    assert finished(s)["result"]["moments"] == want


def test_one_stock_without_prices_does_not_stop_the_scan(kite):
    s = scanner(kite)
    kite.broken = {2: 1}  # once: the second try works
    s.start({})
    assert finished(s)["result"]["failed"] == []
    kite.broken = {3: 99}
    s.start({})
    r = finished(s)["result"]
    assert r["failed"] == ["BBB"] and [x["symbol"] for x in r["moments"][0]["readings"]] == ["AAA"]


def test_earlier_day_shows_what_followed(kite):
    s, earlier = scanner(kite), list(STOCK)[-2]
    s.start({"date": earlier, "symbols": ["bbb"]})
    r = finished(s)["result"]
    row = r["moments"][1]["readings"][0]
    assert r["date"] == earlier and row["symbol"] == "BBB"
    assert row["moved"] == pytest.approx(abs(STOCK[earlier][22][3] / STOCK[earlier][8][0] - 1)) and row["was_big"] in (True, False)


def test_failed_scan_keeps_the_last_result_and_explains(kite):
    s = scanner(kite)
    s.start({})
    good = finished(s)["result"]
    kite.error = type("TokenException", (Exception,), {})("secret-token is wrong")
    s.start({})
    state = finished(s)
    assert state["status"] == "failed" and "login" in state["error"] and "secret" not in state["error"] and state["result"] == good
    kite.error = None
    s.start({"symbols": ["NOSUCH"]})
    assert "NOSUCH" in finished(s)["error"]
    s.start({"date": "2020-01-01"})
    assert "Nothing to scan" in finished(s)["error"]


def test_one_scan_at_a_time(kite):
    kite.gate = threading.Event()
    s = scanner(kite)
    s.start({})
    with pytest.raises(ScanBusy):
        s.start({})
    kite.gate.set()
    assert finished(s)["status"] == "done"


def test_not_logged_in(tmp_path):
    cfg = AppConfig(kite_access_token_file=str(tmp_path / "none"))
    with pytest.raises(ScanError, match="login"):
        KitePrices(cfg, FakeClock(NOON)).open(["NSE:AAA"])


@pytest.mark.parametrize("bad", [[], [" "], "AAA", [1], ["BSE:AAA"], ["A/B"], ["NSE:NIFTY 50"], [f"S{i}" for i in range(61)]])
def test_refused_symbols(bad):
    with pytest.raises(ValueError):
        symbols_from(bad)


def test_symbols_are_tidied():
    assert symbols_from([" lt", "NSE:LT", "m&m", "BAJAJ-AUTO"]) == ["NSE:LT", "NSE:M&M", "NSE:BAJAJ-AUTO"]


def test_loaders_share_the_request_limit(monkeypatch):
    """A slow scan and the fast gap recovery together stay within the account's limit."""
    clock = [100.0]
    monkeypatch.setattr("algotrade.marketdata.kite_feed._time.monotonic", lambda: clock[0])
    monkeypatch.setattr("algotrade.marketdata.kite_feed._time.sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(HistoricalLoader, "_last_of_all", 0.0)
    live, scan, sent = HistoricalLoader(None), HistoricalLoader(None, 1.0), []
    for loader in (scan, live, live, scan, live, live, scan):
        loader._throttle()
        sent.append((loader, clock[0]))
    times = [t for _, t in sent]
    assert min(b - a for a, b in zip(times, times[1:])) >= .35 - 1e-9
    scans = [t for who, t in sent if who is scan]
    assert min(b - a for a, b in zip(scans, scans[1:])) >= 1 - 1e-9


def test_api(tmp_path, kite):
    api = Api(tmp_path)
    try:
        assert api.get("/api/opportunity")[0] == 409
        api.d.scanner = scanner(kite)
        assert api.get("/api/opportunity")[1]["status"] == "idle"
        assert api.post("/api/opportunity", {}, token=False)[0] == 403
        assert api.post("/api/opportunity", {"date": "2999-01-01"})[0] == 400
        assert api.post("/api/opportunity", {"date": "soon"})[0] == 400
        kite.gate = threading.Event()
        assert api.post("/api/opportunity", {"symbols": ["AAA"]})[0] == 202
        assert api.post("/api/opportunity", {})[0] == 409
        status, r = api.post("/api/replay", {"from": "2026-12-01", "to": "2026-12-02"})
        assert status == 409 and "scan" in r["error"]
        kite.gate.set()
        finished(api.d.scanner)
        assert api.get("/api/opportunity")[1]["result"]["date"] == LAST
    finally:
        api.close()


def test_no_scan_while_a_replay_downloads(tmp_path, kite, monkeypatch):
    api = Api(tmp_path)
    try:
        api.d.scanner = scanner(kite)
        monkeypatch.setattr(api.jobs, "running", lambda: "r1")
        status, r = api.post("/api/opportunity", {})
        assert status == 409 and "replay" in r["error"] and not kite.asked
    finally:
        api.close()


def test_offline_dashboard_has_the_scanner(tmp_path):
    cfg = AppConfig(data_dir=str(tmp_path))
    d = build_dashboard(OfflineApp(cfg), cfg, "config.toml", trading=False, port=0)
    try:
        assert d.scanner.state()["status"] == "idle"
        with pytest.raises(ValueError, match="at least one"):
            d.start_scan(d.scanner, {"symbols": []})
    finally:
        d.server.server_close()
        d.db.close()

