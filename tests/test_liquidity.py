"""The liquidity scanner on made-up prices: its numbers, every filter, missing data, quotes, ranking, pipelines."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from algotrade import __main__
from algotrade.clock import IST
from algotrade.opportunity_scan import KitePrices
from algotrade.scanners.kinds import KINDS, Market, Stock
from algotrade.scanners.liquidity import read_quote, spread_bps
from algotrade.scanners.pipeline import PipelineJob, Step, check_order, measure, sift
from algotrade.scanners.store import ScannerStore

from .test_dashboard_api import Api
from .test_opportunity import INDEX, LAST
from .test_opportunity_scan import finished, kite  # noqa: F401  (a fixture)

DAYS = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(31)]
SCAN = DAYS[30]
OFF = {"min_avg_daily_traded_value_crore": None, "min_avg_daily_volume": None, "min_price": None, "fno_only": False, "max_bid_ask_spread_bps": None}
LIQUID = KINDS["liquidity"]


def day(close=200.0, volume=2_500_000, candles=25):
    """By default 200 x 25 x 100,000 shares: 50 crore."""
    return {q: (close, close, close, close, volume / candles) for q in range(candles)}


def at(hour=11, minute=0, d=SCAN):
    return datetime.fromisoformat(d).replace(hour=hour, minute=minute, tzinfo=IST)


def stock(days=None, today=None, name="X", now=None, upto=7, **market) -> Stock:
    days = {d: day() for d in DAYS[:30]} if days is None else days
    index = {d: day() for d in DAYS[:30]} | {SCAN: day(candles=upto)}
    now = Market(now or at(), **{"fno": frozenset({"X"}), **market})
    return Stock(name, days | {SCAN: day(candles=upto) if today is None else today}, index, SCAN, upto, market=now)


def judged(s: Stock, **params) -> dict:
    return LIQUID.measure(s, LIQUID.clean({**OFF, **params}))


def codes(r: dict) -> list[str]:
    return [x["code"] for x in r["reasons"]]


# ------------------------------------------------------------------ numbers
def test_averages_are_close_times_volume_in_rupees_and_crores():
    days = {d: day() for d in DAYS[:28]} | {DAYS[28]: day(100, 1_000_000), DAYS[29]: day(110, 3_000_000)}
    r = judged(stock(days, today=day(110, candles=7)), lookback_days=2)
    assert r["avg_traded_value"] == pytest.approx((100 * 1_000_000 + 110 * 3_000_000) / 2)
    assert r["avg_traded_value_crore"] == pytest.approx(21.5)
    assert r["avg_volume"] == pytest.approx(2_000_000) and r["observations"] == 2
    assert r["traded_value_source"] == "estimated"


def test_value_uses_the_close_of_the_day_not_of_each_candle():
    days = {d: day() for d in DAYS[:30]}
    days[DAYS[29]] = {q: (100, 120, 100, 120 if q == 24 else 100, 1000) for q in range(25)}
    days[DAYS[28]] = day(100, 25_000)
    assert judged(stock(days, today=day(120, candles=7)), lookback_days=2)["avg_traded_value"] == pytest.approx((100 + 120) / 2 * 25_000)


def test_defaults_are_the_specified_ones():
    assert LIQUID.clean({}) == {"min_avg_daily_traded_value_crore": 50, "min_avg_daily_volume": 100_000, "min_price": 100, "max_bid_ask_spread_bps": None,
                                "fno_only": True, "lookback_days": 20, "rank_by": "avg_traded_value", "rank_order": "descending"}


def test_record_has_every_field():
    r = LIQUID.measure(stock(tokens={"X": 7}), LIQUID.clean({}))
    assert r["passed"] and r["reasons"] == [] and r["text"] == "₹50 cr"
    assert (r["instrument"], r["instrument_token"], r["symbol"], r["timestamp"]) == ("NSE:X", 7, "X", f"{SCAN}T11:00:00+05:30")
    assert (r["price"], r["fno"], r["bid"], r["ask"], r["spread_bps"]) == (200, True, None, None, None)
    assert r["data"] == {"price": "ok", "history": "ok", "fno": "ok", "quote": "not_requested"}


# ------------------------------------------------------------------ filters
@pytest.mark.parametrize("param, limit, over, code", [
    ("min_avg_daily_traded_value_crore", 50, 50.01, "TRADED_VALUE_BELOW_MIN"),
    ("min_avg_daily_volume", 2_500_000, 2_500_001, "VOLUME_BELOW_MIN"),
    ("min_price", 200, 200.05, "PRICE_BELOW_MIN")])
def test_each_lowest_limit_alone_includes_its_boundary_and_is_off_when_empty(param, limit, over, code):
    assert judged(stock(), **{param: limit})["passed"]
    assert codes(judged(stock(), **{param: over})) == [code]
    assert judged(stock(), **{param: None})["passed"]


def quote(bid, ask, age=0):
    return {"X": {"timestamp": at().replace(tzinfo=None) - timedelta(seconds=age), "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]}}}


def test_spread_limit_includes_its_boundary_and_is_off_when_empty():
    assert spread_bps(99, 101) == pytest.approx(200)
    s = stock(quotes=quote(99, 101), quoted_at=at())
    r = judged(s, max_bid_ask_spread_bps=200)
    assert r["passed"] and (r["bid"], r["ask"], r["data"]["quote"]) == (99, 101, "ok") and r["spread_bps"] == pytest.approx(200)
    assert codes(judged(s, max_bid_ask_spread_bps=199)) == ["SPREAD_ABOVE_MAX"]
    assert judged(s)["passed"]


def test_fno_filter():
    assert judged(stock(), fno_only=True)["passed"]
    other = stock(name="Y")
    assert codes(judged(other, fno_only=True)) == ["NOT_FNO"] and judged(other)["passed"] and judged(other)["fno"] is False


def test_past_day_never_uses_todays_fno_list():
    s = stock(historical=True, todays_list=True)
    r = judged(s, fno_only=True)
    assert codes(r) == ["FNO_UNKNOWN"] and r["fno"] is None and r["data"]["fno"] == "historical"
    assert judged(s)["passed"]
    p = LIQUID.clean({})
    assert any("not known" in w for w in LIQUID.warnings({"X": r}, p, s.market)) and any("today's F&O" in w for w in LIQUID.warnings({"X": r}, p, s.market))


def test_all_reasons_are_given_at_once():
    r = LIQUID.measure(stock({d: day(50, 1000) for d in DAYS[:30]}, today=day(50, candles=7), name="Y"), LIQUID.clean({}))
    assert codes(r) == ["PRICE_BELOW_MIN", "TRADED_VALUE_BELOW_MIN", "VOLUME_BELOW_MIN", "NOT_FNO"]


@pytest.mark.parametrize("params", [
    {"lookback_days": 1}, {"lookback_days": 251}, {"lookback_days": 2.5}, {"lookback_days": None}, {"min_avg_daily_traded_value_crore": -1},
    {"min_avg_daily_volume": 10.5}, {"min_price": "100"}, {"min_price": float("inf")}, {"max_bid_ask_spread_bps": -1}, {"fno_only": None},
    {"fno_only": "yes"}, {"fno_only": 1}, {"rank_by": "score"}, {"rank_order": "up"}, {"min_price": True}, {"other": 1}])
def test_refused_settings(params):
    with pytest.raises(ValueError):
        LIQUID.clean(params)


# ------------------------------------------------------------- missing data
def without(*lost):
    return {d: day() for d in DAYS[:30] if d not in lost}


def broken(candle):
    return {d: day() for d in DAYS[:30]} | {DAYS[25]: day() | {3: candle}}


@pytest.mark.parametrize("days", [
    without(*DAYS[:11]),                                                                     # listed 19 days ago
    without(DAYS[25]),                                                                       # a day missing in between
    {d: day() for d in DAYS[:30]} | {DAYS[25]: {q: c for q, c in day().items() if q != 9}},  # a candle missing
    {d: day() for d in DAYS[:30]} | {DAYS[25]: day(volume=0)},
    broken((200, 200, 200, float("nan"), 5)), broken((200, 200, 0, 200, 5)), broken((200, 200, 200, 200, -5))])
def test_incomplete_days_are_not_averaged_nor_counted_as_zero(days):
    r = judged(stock(days), min_avg_daily_volume=1)
    assert codes(r) == ["INSUFFICIENT_HISTORY"] and r["observations"] == 19
    assert r["avg_volume"] is None and r["avg_traded_value"] is None and r["traded_value_source"] is None
    assert r["data"]["history"] == "insufficient" and "19 of 20" in r["text"]


def test_day_without_the_closing_auction_candle_counts():
    assert judged(stock({d: day(candles=24) for d in DAYS[:30]}))["observations"] == 20


def test_history_is_only_needed_by_filters_that_use_it():
    r = judged(stock({}), min_price=100, rank_by="price")
    assert r["passed"] and r["data"]["history"] == "insufficient"


def test_short_special_session_is_not_a_trading_day():
    s = stock(without(DAYS[25]))
    s.index[DAYS[25]] = day(candles=4)
    assert judged(s)["observations"] == 20


def test_stock_without_a_price_on_the_day_is_rejected():
    assert codes(judged(stock(today={}))) == ["NO_PRICE"]


def test_unadjusted_split_is_not_averaged_and_an_adjusted_one_is():
    split = {d: day(1000, 500_000) for d in DAYS[:20]} | {d: day() for d in DAYS[20:30]}
    r = judged(stock(split), min_avg_daily_volume=1)
    assert codes(r) == ["PRICE_BREAK"] and r["avg_volume"] is None and r["data"]["history"] == "price_break"
    assert codes(judged(stock(today=day(100, candles=7)), min_avg_daily_volume=1)) == ["PRICE_BREAK"]  # the split is today
    assert judged(stock(), min_avg_daily_traded_value_crore=50)["passed"]


# --------------------------------------------------------------------- time
def test_todays_unfinished_day_is_left_out_until_the_close():
    busy = day(200, 250_000_000)
    for now, upto in ((at(11), 7), (at(15, 20), 24)):  # 15:20: all but the last candle
        assert judged(stock(today=busy, now=now, upto=upto))["avg_volume"] == pytest.approx(2_500_000)
    assert judged(stock(today=busy, now=at(15, 30), upto=25))["avg_volume"] == pytest.approx((19 * 2_500_000 + 250_000_000) / 20)


def test_nothing_after_the_scan_is_used():
    later = {q: (200, 200, 200, 200 if q < 7 else 900, 1e9 if q >= 7 else 1e5) for q in range(25)}
    r = judged(stock(today=later))
    assert r == judged(stock()) and r["price"] == 200


# -------------------------------------------------------------------- quote
@pytest.mark.parametrize("bad, status", [
    ({}, "missing"), (quote(0, 101), "invalid"), (quote(101, 99), "invalid"), (quote(100, 100), "invalid"), (quote(float("nan"), 101), "invalid"),
    ({"X": {"timestamp": at(), "depth": {"buy": [], "sell": []}}}, "invalid"), ({"X": {"depth": quote(99, 101)["X"]["depth"]}}, "invalid"),
    (quote(99, 101, age=61), "stale"), (quote(99, 101, age=-61), "stale")])
def test_bad_quote_is_reported_and_rejected_only_if_the_filter_is_on(bad, status):
    assert read_quote(bad.get("X"), at())[0] == status
    s = stock(quotes=bad, quoted_at=at())
    r = judged(s, max_bid_ask_spread_bps=1000)
    assert codes(r) == [f"QUOTE_{status.upper()}"] and r["spread_bps"] is r["bid"] is None and r["data"]["quote"] == status
    assert judged(s)["passed"]


def test_quote_of_exactly_the_age_limit_counts():
    assert read_quote(quote(99, 101, age=60)["X"], at())[0] == "ok"


def test_past_day_has_no_quote():
    r = judged(stock(historical=True, quotes=quote(99, 101), quoted_at=at()), max_bid_ask_spread_bps=1000)
    assert codes(r) == ["QUOTE_HISTORICAL"] and r["spread_bps"] is None


# ------------------------------------------------------- ranking, pipelines
def step(id_, kind, **params) -> Step:
    return Step.of({"id": id_, "name": id_, "kind": kind, "params": params})


def several():
    return {n: stock({d: day(c, v) for d in DAYS[:30]}, today=day(c, candles=7), name=n)
            for n, c, v in (("A", 100, 9_000_000), ("B", 400, 3_000_000), ("C", 200, 5_000_000), ("D", 120, 1_000))}


def left(stocks, *steps):
    return sift({n: measure(s, list(steps)) for n, s in stocks.items()}, list(steps))


@pytest.mark.parametrize("by, down", [("avg_traded_value", "BCA"), ("avg_volume", "ACB"), ("price", "BCA")])
def test_ranking_in_both_directions(by, down):
    for order, want in (("descending", down), ("ascending", down[::-1])):
        s = step("l", "liquidity", fno_only=False, min_avg_daily_volume=5000, rank_by=by, rank_order=order)
        assert left(several(), s)[0] == list(want)


def test_spread_ranking_puts_unknown_last_in_both_directions():
    stocks = several()
    quotes = {n: quote(100, ask)["X"] for n, ask in (("A", 102), ("B", 101))}
    for s in stocks.values():
        s.market = Market(at(), quotes=quotes, quoted_at=at())
    for order, want in (("ascending", "BACD"), ("descending", "ABCD")):
        s = step("l", "liquidity", **OFF, rank_by="spread_bps", rank_order=order)
        assert left(stocks, s)[0] == list(want)


def test_top_keeps_the_first_ones_of_the_liquidity_order_also_after_another_filter():
    first = step("l", "liquidity", fno_only=False, rank_by="price", rank_order="ascending")
    names, report = left(several(), first, step("p", "price", min=150), step("t", "top", count=1, by="liquidity"))
    assert names == ["C"] and [(r["in"], r["out"]) for r in report] == [(4, 3), (3, 2), (2, 1)]
    assert report[2]["dropped"] == [{"symbol": "B", "text": "#2"}]
    assert [r["symbol"] for r in report[0]["records"]] == ["A", "C", "B", "D"] and report[0]["dropped"][0]["symbol"] == "D"
    with pytest.raises(ValueError, match="put one before"):
        check_order([step("t", "top", count=1, by="liquidity"), first])


def test_existing_scanners_still_rank_and_filter_the_same_after_it():
    plain = [step("p", "price", min=110), step("t", "top", count=2, by="turnover")]
    assert left(several(), *plain)[0] == left(several(), step("l", "liquidity", **OFF), *plain)[0] == ["B", "C"]
    assert "records" not in left(several(), *plain)[1][0]
    assert Step.of({"id": "t", "name": "t", "kind": "top", "params": {"count": 5, "by": "gain"}}).rule == "Top 5 by gain today"  # saved before


# ------------------------------------------------------------ with the app
def job(kite) -> PipelineJob:  # noqa: F811
    asked = kite.quoted = []
    kite.quote = lambda keys: asked.append(keys) or {
        "NSE:AAA": {"timestamp": kite.clock.now().replace(tzinfo=None), "depth": {"buy": [{"price": 999}], "sell": [{"price": 1001}]}}}
    prices = KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    return PipelineJob(prices, kite.clock, ScannerStore(Path(kite.cfg.data_dir) / "scanners.json"), lambda: ["NSE:AAA"])


SMALL = {**OFF, "fno_only": True, "min_avg_daily_volume": 20_000}


def run(j, body):
    j.start(body)
    state = finished(j)
    assert state["status"] == "done", state["error"]
    return state["result"]


def test_live_run_loads_each_stock_once_and_quotes_once_only_if_needed(kite):  # noqa: F811
    j = job(kite)
    a = j.store.save_scanner({"name": "Liquid", "kind": "liquidity", "params": SMALL})["id"]
    b = j.store.save_scanner({"name": "Volume", "kind": "relative_volume", "params": {"min": 0}})["id"]
    c = j.store.save_scanner({"name": "Tight", "kind": "liquidity", "params": {**SMALL, "max_bid_ask_spread_bps": 25}})["id"]
    run(j, {"steps": [a]})
    before = len(kite.asked)
    r = run(j, {"steps": [a, b]})
    assert len(kite.asked) - before == 3 and kite.quoted == []  # the index and two stocks: today's candles only
    assert len(r["passed"]) == 2 and r["steps"][0]["warnings"] == []
    r = run(j, {"steps": [c]})
    assert kite.quoted == [["NSE:AAA", "NSE:BBB"]] and [p["symbol"] for p in r["passed"]] == ["AAA"]
    aaa, bbb = r["steps"][0]["records"]
    assert aaa["spread_bps"] == pytest.approx(20) and aaa["instrument_token"] == 2 and aaa["timestamp"] == kite.clock.now().isoformat(timespec="seconds")
    assert bbb["reasons"][0]["code"] == "QUOTE_MISSING" and "1 of 2" in r["steps"][0]["warnings"][0]


def test_failing_quotes_are_reported_not_invented(kite):  # noqa: F811
    j = job(kite)
    a = j.store.save_scanner({"name": "By spread", "kind": "liquidity", "params": {**SMALL, "rank_by": "spread_bps"}})["id"]
    kite.quote = lambda keys: (_ for _ in ()).throw(OSError("down"))
    r = run(j, {"steps": [a]})
    assert len(r["passed"]) == 2 and r["passed"][0]["values"][a]["value"] is None and "2 of 2" in r["steps"][0]["warnings"][0]


def test_past_day_is_seen_at_its_close_without_todays_facts(kite):  # noqa: F811
    j = job(kite)
    past = list(INDEX)[-5]
    strict = j.store.save_scanner({"name": "Strict", "kind": "liquidity", "params": {**SMALL, "max_bid_ask_spread_bps": 25}})["id"]
    free = j.store.save_scanner({"name": "Free", "kind": "liquidity", "params": {**SMALL, "fno_only": False}})["id"]
    r = run(j, {"steps": [strict], "date": past})
    assert r["passed"] == [] and kite.quoted == []
    assert codes(r["steps"][0]["records"][0]) == ["FNO_UNKNOWN", "QUOTE_HISTORICAL"] and len(r["steps"][0]["warnings"]) == 3
    r = run(j, {"steps": [free], "date": past})
    assert len(r["passed"]) == 2 and r["steps"][0]["records"][0]["timestamp"] == f"{past}T15:30:00+05:30"
    assert "today's F&O stocks" in r["steps"][0]["warnings"][0]
    # the last day asked for by its date is today, so nothing is missing
    assert len(run(j, {"steps": [j.store.save_scanner({"name": "L", "kind": "liquidity", "params": SMALL})["id"]], "date": LAST})["passed"]) == 2


def test_api_saves_it_and_refuses_a_top_without_it(tmp_path, kite):  # noqa: F811
    api = Api(tmp_path)
    try:
        api.d.pipelines = job(kite)
        s = api.post("/api/scanners/save", {"name": "Liquid", "kind": "liquidity", "params": {"fno_only": False, "max_bid_ask_spread_bps": 10}})[1]["scanners"][0]
        assert s["params"]["lookback_days"] == 20 and "₹50 crore" in s["rule"] and "10 bps" in s["rule"]
        top = api.post("/api/scanners/save", {"name": "Top", "kind": "top", "params": {"by": "liquidity"}})[1]["saved"]["id"]
        status, answer = api.post("/api/pipelines/run", {"steps": [top]})
        assert status == 400 and "put one before" in answer["error"]
        assert next(p for k in api.get("/api/scanners")[1]["kinds"] if k["id"] == "liquidity" for p in k["params"] if p["name"] == "fno_only")["flag"]
    finally:
        api.close()


def test_command_line_runs_it_with_its_defaults(kite, tmp_path, monkeypatch, capsys):  # noqa: F811
    config = tmp_path / "config.toml"
    config.write_text(f'mode = "paper"\ndata_dir = "{Path(kite.cfg.data_dir).as_posix()}"\n', encoding="utf-8")
    monkeypatch.setattr(KitePrices.__init__, "__defaults__", (lambda cfg: kite, 0))
    monkeypatch.setattr(__main__, "SystemClock", lambda: kite.clock)
    __main__.main(["pipeline", "--config", str(config), "--kind", "liquidity"])
    out = capsys.readouterr().out
    assert "Liquidity: 2 rejected" in out and "TRADED_VALUE_BELOW_MIN 2" in out and "not a trade signal" in out
    with pytest.raises(SystemExit, match="No scanner"):
        __main__.main(["pipeline", "--config", str(config), "--kind", "luck"])
