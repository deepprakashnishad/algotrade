"""Consolidation Opportunity Scanner on other timeframes than daily: one engine, candles of any length.

The daily stories of test_consolidation_scanner are laid out as intraday candles of synthetic
sessions (24 fifteen-minute candles, 09:15 to 15:15, like the 2026 days without a closing candle):
the same sequence of candles must give the same result whatever their timeframe.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from algotrade.clock import IST
from algotrade.scanners import bars as B
from algotrade.scanners import consolidation as c
from algotrade.scanners.kinds import KINDS, Market, Stock
from algotrade.scanners.pipeline import Step

from .test_consolidation_scanner import BREAKDOWN, BREAKOUT, candles, story

KIND = KINDS["consolidation"]
START = date(2026, 1, 1)
DAY = 24  # fifteen-minute candles a session
K = {"15m": 1, "30m": 2, "1h": 4}


def run(s, **params):
    return KIND.measure(s, KIND.clean(params))


def padded(bars, per_day):
    """Flat candles in front, so that the last candle ends a session."""
    first = bars[0]
    return [(first[0], first[0] + 1, first[0] - 1, first[0])] * (-len(bars) % per_day) + list(bars)


def day(i: int) -> str:
    return (START + timedelta(days=i)).isoformat()


def intraday(bars, tf, upto=None, extra=None):
    """``bars`` as consecutive ``tf`` candles of whole sessions; the run at the end of the last candle
    (``upto``: completed fifteen-minute candles of the last day instead, the run in the middle of it)."""
    k = K[tf]
    per_day = DAY // k
    days: dict[str, dict] = {}
    for i, (o, h, l, cl) in enumerate(bars):
        d, slot = day(i // per_day), (i % per_day) * k
        days.setdefault(d, {})[slot] = (o, h, l, cl, 1000)
        for q in range(slot + 1, slot + k):
            days[d][q] = (cl, cl, cl, cl, 0)
    index = {d: {q: (1, 1, 1, 1, 0) for q in range(DAY)} for d in days}
    today = max(days)
    upto = DAY if upto is None else upto
    minutes = 15 * 60 + 30 if upto == DAY else 9 * 60 + 15 + 15 * upto  # after the close, or at the end of candle ``upto``
    as_of = datetime.fromisoformat(f"{today}T{minutes // 60:02d}:{minutes % 60:02d}").replace(tzinfo=IST)
    return Stock("X", days | (extra or {}), index, today, upto, market=Market(as_of))


def daily(bars):
    """The same candles as whole days, the run after the close of the last."""
    days = {day(i): candles(*b) for i, b in enumerate(bars)}
    return Stock("X", days, {}, day(len(bars) - 1), 25)


FIELDS = ("passed", "signal", "status", "direction", "consolidation_candles", "support", "resistance", "atr", "width_atr",
          "efficiency", "level", "distance_atr", "signal_age", "penetration_atr", "close_penetration_atr", "sweep_extreme",
          "dominance_score", "alignment", "confirmation_volume_ratio")


def normal(r):
    return {f: pytest.approx(r[f]) if isinstance(r[f], float) else r[f] for f in FIELDS} | {"codes": [x["code"] for x in r["reasons"]]}


STORIES = {
    "breakout": story(BREAKOUT),
    "breakdown": story(BREAKDOWN),
    "bullish sweep": story((1000, 1001, 990, 998)),
    "bearish sweep": story((1000, 1010, 999, 1002)),
    "sweep over two candles": story((1000, 1001, 993, 994.8), (995, 999, 991, 998)),
    "failed breakout": story(BREAKOUT, (1009, 1011, 1001, 1003)),
    "extended": story(BREAKOUT, (1012, 1030, 1011, 1028)),
    "range, nothing yet": story(k=12),
}


@pytest.mark.parametrize("tf", K)
@pytest.mark.parametrize("name", STORIES)
def test_the_same_candles_give_the_same_result_on_every_timeframe(name, tf):
    bars = padded(STORIES[name], DAY // K[tf])
    want, got = run(daily(bars)), run(intraday(bars, tf), timeframe=tf)
    assert normal(got) == normal(want)
    assert got["timeframe"] == got["atr_timeframe"] == tf and want["timeframe"] == "1d"
    assert got["unit"] == "candles" and want["unit"] == "sessions"


def test_both_directions_and_both_sweeps_pass_on_15_minutes_and_on_1_hour():
    for tf in ("15m", "1h"):
        got = {n: run(intraday(padded(STORIES[n], DAY // K[tf]), tf), timeframe=tf) for n in list(STORIES)[:4]}
        assert {n: (r["passed"], r["signal"]) for n, r in got.items()} == {
            "breakout": (True, "breakout"), "breakdown": (True, "breakdown"),
            "bullish sweep": (True, "bullish_sweep"), "bearish sweep": (True, "bearish_sweep")}
        r = got["breakout"]
        assert r["signal_age"] == r["signal_age_candles"] == 0 and r["signal_state"] == "Confirmed"
        assert r["confirmation_time"].endswith("15:15:00+05:30") and r["consolidation_candles"] == 8
        assert r["consolidation_start_time"] < r["consolidation_end_time"] < r["confirmation_time"]


def wilder(rows, n=14):
    atr, prev = None, None
    out = []
    trs = []
    for o, h, l, cl in rows:
        tr = h - l if prev is None else max(h - l, abs(h - prev), abs(l - prev))
        trs.append(tr)
        prev = cl
        atr = sum(trs) / n if len(trs) == n else (atr * (n - 1) + tr) / n if len(trs) > n else None
        out.append(atr)
    return out


def test_atr_is_of_the_scanner_timeframe():
    bars = padded(STORIES["breakout"], 6)
    s = intraday(bars, "1h")
    hourly = run(s, timeframe="1h")
    assert hourly["atr"] == pytest.approx(wilder(bars)[len(bars) - 2])  # of the hourly candles before the event
    s = intraday(bars, "1h")
    days = run(s, timeframe="1d", min_sessions=2, max_sessions=3, atr_period=2)
    assert days["atr"] != pytest.approx(hourly["atr"])  # daily candles of the same stock: another ATR


def test_age_and_reclaim_count_candles_across_the_night():
    """A sweep from the last hourly candle of a session, back inside with the second of the next."""
    events = [(1000, 1001, 993, 994.8), (995, 996, 992, 994.9), (995, 999, 991, 998)]
    head = padded(story(), 6)[6:]  # the story ending a session, minus one session so the sweep starts at its end
    bars = [head[0]] * 5 + head + events  # the first event is the last candle of a session
    per = len(bars) - 3
    assert per % 6 == 5
    s = intraday(bars, "1h", upto=8)  # 11:15: the second candle of the next day has ended, the third is forming
    r = run(s, timeframe="1h")
    assert r["passed"] and r["signal"] == "bullish_sweep", r["reasons"]
    assert r["event_date"].endswith("T14:15") and r["confirmation_date"].endswith("T10:15")
    assert r["event_date"][:10] < r["confirmation_date"][:10]
    assert r["signal_age"] == 1  # the candle that holds 11:15 is 0
    s = intraday(bars, "1h", upto=8)
    assert run(s, timeframe="1h", reclaim_sessions=1)["signal"] != "bullish_sweep"  # back inside two candles later


def test_an_unfinished_candle_confirms_nothing_unless_provisional():
    bars = padded(story(), 6) + [BREAKOUT]  # the breakout candle is the first of a new session
    s = intraday(bars, "1h", upto=2)  # 09:45: half of it
    r = run(s, timeframe="1h")
    assert r["signal"] is None and not r["passed"]
    r = run(intraday(bars, "1h", upto=2), timeframe="1h", provisional=True)
    assert r["signal"] == "breakout" and r["provisional"] and r["signal_state"] == "Provisional" and r["signal_age"] == 0
    r = run(intraday(bars, "1h", upto=4), timeframe="1h")  # 10:15: it has ended
    assert r["signal"] == "breakout" and not r["provisional"] and r["signal_age"] == 1


def test_candles_are_cut_at_the_session_and_the_short_closing_candle_keeps_its_length():
    rows = {q: (100 + q, 101 + q, 99 + q, 100 + q, 10) for q in range(25)}  # 09:15 to 15:30
    days = {day(0): rows, day(1): rows}
    index = {d: {q: (1, 1, 1, 1, 0) for q in range(25)} for d in days}
    s = Stock("X", days, index, day(1), 25, market=Market(datetime.fromisoformat(f"{day(1)}T15:30").replace(tzinfo=IST)))
    h = B.history(s, False, "1h")
    assert [b.key[11:] for b in h.days[:7]] == ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
    assert {b.key[:10] for b in h.days[:7]} == {day(0)} and h.days[7].key == f"{day(1)}T09:15"  # no candle across the night
    last = h.days[6]
    assert (last.span, last.end[11:16], last.open, last.volume) == (15, "15:30", 124, 10)
    assert h.days[5].span == 60 and h.days[5].volume == 40 and h.age(13) == 0 and h.final


def test_a_missing_candle_is_a_gap_and_a_missing_closing_candle_is_not():
    rows = {q: (100, 101, 99, 100, 10) for q in range(24)}  # no 15:15-15:30 candle, which NIFTY has
    days = {day(0): rows, day(1): {q: c for q, c in rows.items() if q != 6}}  # 10:45 missing on the second day
    index = {d: {q: (1, 1, 1, 1, 0) for q in range(25)} for d in days}
    s = Stock("X", days, index, day(1), 25, market=Market(datetime.fromisoformat(f"{day(1)}T15:30").replace(tzinfo=IST)))
    h = B.history(s, False, "1h")
    keys = [b.key[11:] for b in h.days]
    assert keys == ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "09:15", "11:15", "12:15", "13:15", "14:15"]
    assert h.gaps == {7}  # only where 10:15-11:15 would be, never a candle made of three quarters


def test_weeks_end_on_friday_and_a_forming_week_is_only_provisional():
    monday = date(2026, 11, 30)
    whole = {q: (100, 101, 99, 100, 10) for q in range(25)}
    days = {(monday + timedelta(days=i)).isoformat(): whole for i in range(12) if (monday + timedelta(days=i)).weekday() < 5}
    index = dict(days)
    for today, final in (("2026-12-10", False), ("2026-12-11", True)):  # Thursday, then Friday after the close
        s = Stock("X", days, index, today, 25, market=Market(datetime.fromisoformat(f"{today}T15:30").replace(tzinfo=IST)))
        h = B.history(s, False, "1w")
        assert [b.key for b in h.days] == ["2026-11-30"] + (["2026-12-07"] if final else [])
        assert h.days[0].span == 5 and h.final == final and h.days[0].end.startswith("2026-12-04")
        p = B.history(Stock("X", days, index, today, 25, market=s.market), True, "1w")
        assert p.days[-1].key == "2026-12-07" and p.days[-1].provisional != final


def test_volume_is_compared_per_minute_so_the_short_closing_candle_is_fair():
    bars = [B.Bar(str(i), 1, 1, 1, 1, 1000, span=60) for i in range(20)] + [B.Bar("x", 1, 1, 1, 1, 250, span=15)]
    assert c.volume_ratio(bars, 20) == pytest.approx(1.0)
    days = [B.Bar(str(i), 1, 1, 1, 1, 1000) for i in range(20)] + [B.Bar("x", 1, 1, 1, 1, 1500)]
    assert c.volume_ratio(days, 20) == pytest.approx(1.5)  # daily: plain volumes, as before


def test_a_saved_scanner_without_a_timeframe_is_daily_and_unchanged():
    old = {"min_sessions": 7, "max_sessions": 200, "atr_period": 14, "min_dominance": "strong", "alignment": "aligned"}
    step = Step.of({"id": "a", "name": "Test", "kind": "consolidation", "params": old})
    assert step.params["timeframe"] == "1d"
    s = daily(story(BREAKOUT))
    assert run(s, **old) == run(daily(story(BREAKOUT)), **old, timeframe="1d")
    with pytest.raises(ValueError):
        KIND.clean({"timeframe": "1m"})  # Kite's 1-minute history is too short to offer


def test_scanners_of_different_timeframes_in_one_pipeline_keep_their_own_settings():
    bars = padded(STORIES["breakout"], 6)
    steps = [Step.of({"id": i, "name": i, "kind": "consolidation", "params": params}) for i, params in (
        ("hourly-provisional", {"timeframe": "1h", "provisional": True}), ("hourly", {"timeframe": "1h"}),
        ("daily", {"timeframe": "1d", "min_sessions": 2, "max_sessions": 3, "atr_period": 2}))]
    s = intraday(bars, "1h", upto=22)
    out = {st.id: st.kind.measure(s, st.params) for st in steps}  # one stock, as in a pipeline: they share its candles
    alone = run(intraday(bars, "1h", upto=22), timeframe="1h")
    assert out["hourly"] == alone  # a provisional scanner before it changed nothing it sees
    assert out["hourly-provisional"]["timeframe"] == out["hourly"]["timeframe"] == "1h" and out["daily"]["timeframe"] == "1d"
    assert out["daily"]["atr"] != out["hourly"]["atr"]


def test_later_candles_change_nothing_intraday():
    bars = padded(STORIES["bullish sweep"], 6)
    later = {(START + timedelta(days=500)).isoformat(): {q: (1, 9999, 0, 5, 10 ** 9) for q in range(DAY)}}
    for tf in ("15m", "1h"):
        upto = 20
        a = run(intraday(padded(STORIES["bullish sweep"], DAY // K[tf]), tf, upto=upto), timeframe=tf)
        s = intraday(padded(STORIES["bullish sweep"], DAY // K[tf]), tf, upto=upto, extra=later)
        assert run(s, timeframe=tf) == a
    full = intraday(bars, "1h")
    rows = dict(full.days[full.date])
    cut = Stock("X", {**full.days, full.date: {q: (1, 9999, 0, 5, 10 ** 9) if q >= 12 else c for q, c in rows.items()}},
                full.index, full.date, 12, market=Market(datetime.fromisoformat(f"{full.date}T12:15").replace(tzinfo=IST)))
    same = Stock("X", {**full.days, full.date: {q: c for q, c in rows.items() if q < 12}},
                 full.index, full.date, 12, market=Market(datetime.fromisoformat(f"{full.date}T12:15").replace(tzinfo=IST)))
    assert run(cut, timeframe="1h") == run(same, timeframe="1h")
