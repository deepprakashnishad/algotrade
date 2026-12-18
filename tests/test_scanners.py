"""Scanner kinds on hand-made prices, saving to a file, pipelines, the API and the command line."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from algotrade import __main__
from algotrade.opportunity_scan import KitePrices
from algotrade.scanners import kinds
from algotrade.scanners.kinds import KINDS, Stock
from algotrade.scanners.pipeline import PipelineJob, Step, measure, moment, sift
from algotrade.scanners.store import ScannerStore, StoreError

from .test_dashboard_api import Api
from .test_opportunity import INDEX, LAST, STOCK, cut
from .test_opportunity_scan import TODAY, finished, kite  # noqa: F401  (a fixture)


def flat(close: float, volume: float = 100, spread: float = 1, first: float | None = None) -> dict:
    """A whole day that goes from ``first`` to ``close``, ``spread`` around both."""
    first = close if first is None else first
    top, low = max(first, close) + spread, min(first, close) - spread
    return {q: (first if q == 0 else close, top, low, close, volume) for q in range(25)}


def stock(closes: list[float], today: dict | None = None, upto: int = 25, **kw) -> Stock:
    days = {(date(2025, 1, 1) + timedelta(days=i)).isoformat(): flat(c, **kw) for i, c in enumerate(closes)}
    d = (date(2025, 1, 1) + timedelta(days=len(closes))).isoformat()
    return Stock("X", {**days, d: flat(closes[-1]) if today is None else today}, {}, d, upto)


def value(kind: str, s: Stock, **params):
    k = KINDS[kind]
    p = k.clean(params)
    x = k.measure(s, p)
    return x, x is not None and (k.passes is None or k.passes(x, p))


# ------------------------------------------------------------------- kinds
def test_price_change_and_gap_use_the_last_close():
    s = stock([100] * 5, flat(104, first=102), upto=3)
    assert value("price", s, min=100, max=110) == (104, True)
    assert value("price", s, min=None, max=103) == (104, False)
    assert value("change", s, min=3, max=5) == (pytest.approx(4), True)
    assert value("change", s, min=None, max=-1)[1] is False
    assert value("gap", s, min=2, max=None) == (pytest.approx(2), True)


def test_turnover_and_relative_volume():
    s = stock([100] * 20, flat(100, volume=300), upto=8, volume=1e6)
    assert value("turnover", s, min=200, days=20) == (pytest.approx(250), True)  # 25 candles of 1,000,000 shares at 100
    s = stock([100] * 20, flat(100, volume=300), upto=8)
    assert value("relative_volume", s, min=3, days=20) == (pytest.approx(3), True)
    assert value("relative_volume", s, min=3.1, days=20)[1] is False
    assert value("relative_volume", stock([100] * 19), min=1, days=20) == (None, False)


def test_moving_average_uses_whole_days_only():
    half = stock([100] * 10, flat(110), upto=10)
    assert value("sma", half, side="above", days=10) == (pytest.approx(10), True)
    over = stock([100] * 10, flat(110))  # now today belongs to the average
    assert value("sma", over, side="above", days=10)[0] == pytest.approx((110 / 101 - 1) * 100)
    assert value("sma", half, side="below", days=10)[1] is False
    assert value("sma", half, side="above", days=11) == (None, False)


def test_rsi_adx_and_range():
    rising = stock([100 + i for i in range(100)])
    assert value("rsi", rising, min=60, max=None)[1] and not value("rsi", rising, min=None, max=40)[1]
    assert value("adx", rising, min=40)[1]
    assert value("rsi", stock([100] * 60), min=1, max=99)[0] is None  # fewer than five lengths
    assert value("atr", stock([100] * 20), min=1.9, max=2.1, days=14) == (pytest.approx(2), True)


def test_near_a_high_counts_breakouts_and_ignores_today_in_the_level():
    closes = [100] * 25
    assert value("extreme", stock(closes, flat(100.5)), which="high", within=1, days=20)[1]
    assert value("extreme", stock(closes, flat(130)), which="high", within=0, days=20)[1]
    assert not value("extreme", stock(closes, flat(95)), which="high", within=1, days=20)[1]
    assert value("extreme", stock(closes, flat(95)), which="low", within=1, days=20)[1]


def test_archived_chance_of_a_big_move_is_no_input_to_a_pipeline():
    assert "big_move" not in KINDS
    with pytest.raises(ValueError):
        KINDS["top"].clean({"by": "big_move"})


@pytest.mark.parametrize("kind", KINDS)
def test_no_kind_sees_later_candles(kind):
    params = KINDS[kind].clean({})
    for upto in (3, 9, 20):
        early = Stock("X", cut(STOCK, LAST, upto), cut(INDEX, LAST, upto), LAST, upto)
        late = Stock("X", STOCK, INDEX, LAST, upto)
        assert KINDS[kind].measure(early, params) == KINDS[kind].measure(late, params)


@pytest.mark.parametrize("kind", KINDS)
def test_every_kind_can_be_shown(kind):
    k = KINDS[kind]
    p = k.clean({})
    x = k.measure(Stock("X", STOCK, INDEX, LAST, 25), p)
    assert x is not None and kinds.text(k, x, p) and k.rule(p) and json.dumps(kinds.describe())


@pytest.mark.parametrize("kind, params", [
    ("price", {"min": None}), ("price", {"min": 10, "max": 5}), ("price", {"min": "10"}), ("price", {"min": True}), ("price", {"min": -1}),
    ("price", {"min": float("nan")}), ("sma", {"days": 2.5}), ("sma", {"days": 1}), ("sma", {"side": "left"}), ("sma", {"days": None}),
    ("top", {"by": "luck"}), ("price", {"other": 1}), ("price", [])])
def test_refused_settings(kind, params):
    with pytest.raises(ValueError):
        KINDS[kind].clean(params)


# ---------------------------------------------------------------- pipeline
def step(id_, kind, **params) -> Step:
    return Step.of({"id": id_, "name": id_, "kind": kind, "params": params})


def test_order_matters_for_a_ranking_and_the_counts_add_up():
    stocks = {"A": stock([100] * 20, volume=3e6), "B": stock([50] * 20, volume=9e6), "C": stock([200] * 20, volume=1e6), "D": stock([100] * 3)}
    cheap, best = step("cheap", "price", min=None, max=150), step("best", "top", count=1, by="turnover")

    def left(*steps):
        return sift({n: measure(s, list(steps)) for n, s in stocks.items()}, list(steps))

    assert left(cheap, best)[0] == ["B"]
    assert left(step("dear", "price", min=80, max=None), best)[0] == ["A"]
    assert left(best, step("dear", "price", min=80, max=None))[0] == []  # B wins the ranking, then fails the price
    names, report = left(cheap, best)
    assert [(r["in"], r["out"]) for r in report] == [(4, 3), (3, 1)]
    assert [d["symbol"] for d in report[0]["dropped"]] == ["C"] and report[0]["dropped"][0]["text"] == "₹200.00"
    assert report[1]["unknown"] == ["D"] and [d["symbol"] for d in report[1]["dropped"]] == ["A"]


def test_stock_without_prices_today_is_dropped():
    gone = Stock("X", {d: c for d, c in STOCK.items() if d < LAST}, INDEX, LAST, 10)
    assert measure(gone, [step("p", "price")]) == {"p": None}


def test_moment_is_the_last_completed_candle():
    assert moment(cut(INDEX, LAST, 9), None) == (LAST, 9)
    assert moment(INDEX, date.fromisoformat(list(INDEX)[-2])) == (list(INDEX)[-2], 25)


# -------------------------------------------------------------------- store
@pytest.fixture
def store(tmp_path):
    return ScannerStore(tmp_path / "data" / "scanners.json")


def test_saved_scanners_survive_a_restart(store):
    a = store.save_scanner({"name": "  Not   cheap ", "kind": "price", "params": {"min": 200, "max": None}})
    p = store.save_pipeline({"name": "Mine", "universe": "own", "symbols": ["lt", "NSE:TCS"], "steps": [a["id"]]})
    again = ScannerStore(store.path).all()
    assert again == {"scanners": [a], "pipelines": [p]}
    assert a["name"] == "Not cheap" and p["symbols"] == ["LT", "TCS"]
    b = store.save_scanner({"id": a["id"], "name": "Dear", "kind": "price", "params": {"min": 900}})
    assert b["id"] == a["id"] and [s["name"] for s in store.all()["scanners"]] == ["Dear"]


def test_names_and_references_are_checked(store):
    a = store.save_scanner({"name": "One", "kind": "price", "params": {}})
    for bad in ({"name": "one", "kind": "price"}, {"name": " ", "kind": "price"}, {"name": "x" * 61, "kind": "price"}, {"name": "Two", "kind": "magic"}):
        with pytest.raises(ValueError):
            store.save_scanner(bad)
    for bad in ({"steps": []}, {"steps": ["nope"]}, {"steps": [a["id"], a["id"]]}, {"steps": [a["id"]], "universe": "all"},
                {"steps": [a["id"]], "universe": "own", "symbols": []}):
        with pytest.raises(ValueError):
            store.save_pipeline({"name": "P", **bad})
    p = store.save_pipeline({"name": "P", "steps": [a["id"]]})
    with pytest.raises(ValueError, match="used in P"):
        store.delete_scanner(a["id"])
    store.delete_pipeline(p["id"])
    store.delete_scanner(a["id"])
    assert store.all() == {"scanners": [], "pipelines": []}
    with pytest.raises(KeyError):
        store.delete_scanner(a["id"])


@pytest.mark.parametrize("content", ["{", "[]", '{"version": 99, "scanners": [], "pipelines": []}'])
def test_damaged_file_is_never_overwritten(store, content):
    store.path.parent.mkdir()
    store.path.write_text(content, encoding="utf-8")
    with pytest.raises(StoreError):
        store.save_scanner({"name": "One", "kind": "price"})
    assert store.path.read_text(encoding="utf-8") == content


# ----------------------------------------------------------- job, API, CLI
def job(kite) -> PipelineJob:  # noqa: F811
    prices = KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    from pathlib import Path
    return PipelineJob(prices, kite.clock, ScannerStore(Path(kite.cfg.data_dir) / "scanners.json"), lambda: ["NSE:AAA"])


def test_run_saved_and_unsaved_selection(kite):  # noqa: F811
    j = job(kite)
    a = j.store.save_scanner({"name": "Any price", "kind": "price", "params": {"min": 1}})["id"]
    t = j.store.save_scanner({"name": "First", "kind": "top", "params": {"count": 1, "by": "gain"}})["id"]
    p = j.store.save_pipeline({"name": "Both", "steps": [a, t]})["id"]
    j.start({"id": p})
    r = finished(j)["result"]
    assert r["name"] == "Both" and r["date"] == LAST and r["until"] == "12:00" and r["stocks"] == 2
    assert [(s["in"], s["out"]) for s in r["steps"]] == [(2, 2), (2, 1)] and len(r["passed"]) == 1
    assert r["passed"][0]["price"] == STOCK[LAST][10][3] and set(r["passed"][0]["values"]) == {a, t}
    j.start({"universe": "watchlist", "steps": [a], "date": list(STOCK)[-2]})
    r = finished(j)["result"]
    assert r["name"] is None and [x["symbol"] for x in r["passed"]] == ["AAA"] and r["until"] == "15:30"


def test_scanner_whose_kind_is_gone_is_shown_but_not_run(kite, monkeypatch):  # noqa: F811
    j = job(kite)
    a = j.store.save_scanner({"name": "Old", "kind": "gap"})["id"]
    monkeypatch.delitem(KINDS, "gap")
    [s] = j.state()["scanners"]
    assert "gap" in s["problem"]
    with pytest.raises(ValueError, match="gap"):
        j.start({"steps": [a]})


def test_api(tmp_path, kite):  # noqa: F811
    api = Api(tmp_path)
    try:
        assert api.get("/api/scanners")[0] == 409
        api.d.pipelines = job(kite)
        assert [k["id"] for k in api.get("/api/scanners")[1]["kinds"]] == list(KINDS)
        new = {"name": "Any", "kind": "price", "params": {"min": 1}}
        assert api.post("/api/scanners/save", new, token=False)[0] == 403
        status, r = api.post("/api/scanners/save", new)
        assert status == 200 and r["scanners"][0]["rule"] == "Price at least ₹1"
        a = r["saved"]["id"]
        assert api.post("/api/scanners/save", new)[0] == 400
        assert api.post("/api/scanners/delete", {"id": "zz"})[0] == 404
        assert api.post("/api/scanners/explode", {})[0] == 404
        p = api.post("/api/pipelines/save", {"name": "P", "steps": [a]})[1]["saved"]["id"]
        assert api.post("/api/pipelines/run", {"id": p})[0] == 202
        finished(api.d.pipelines)
        assert len(api.get("/api/scanners")[1]["result"]["passed"]) == 2
        assert api.post("/api/pipelines/run", {"id": "zz"})[0] == 400
        api.d.pipelines.store.path.write_text("{", encoding="utf-8")
        assert api.get("/api/scanners")[1]["code"] == "STORE_UNAVAILABLE"
    finally:
        api.close()


def test_command_line(kite, tmp_path, monkeypatch, capsys):  # noqa: F811
    config = tmp_path / "config.toml"
    config.write_text(f'mode = "paper"\ndata_dir = {json.dumps(kite.cfg.data_dir)}\n', encoding="utf-8")
    monkeypatch.setattr("algotrade.opportunity_scan.kite_client", lambda cfg: kite)
    monkeypatch.setattr(KitePrices.__init__, "__defaults__", (lambda cfg: kite, 0))
    monkeypatch.setattr(__main__, "SystemClock", lambda: kite.clock)
    args = ["pipeline", "--config", str(config)]
    __main__.main(args)
    assert "No pipeline saved yet" in capsys.readouterr().out
    s = job(kite).store
    s.save_pipeline({"name": "Morning", "steps": [s.save_scanner({"name": "Any", "kind": "price", "params": {"min": 1}})["id"]]})
    __main__.main(args)
    assert capsys.readouterr().out.strip() == "Morning"
    __main__.main([*args, "--name", "morning"])
    out = capsys.readouterr().out
    assert f"until 12:00 on {TODAY}" in out and "AAA" in out and "not a trade signal" in out
    with pytest.raises(SystemExit, match="No pipeline"):
        __main__.main([*args, "--name", "other"])
