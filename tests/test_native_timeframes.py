"""Scanner timeframes fetched from Kite at their own interval, with a pretend Kite that answers every
interval from the same made-up 1-minute prices, the way Kite does: candles anchored to 09:15, days
from 00:00, weeks stamped with their first trading day, and the candle still forming with what has
traded so far."""
from __future__ import annotations

import gzip
import json
import random
from functools import lru_cache
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from algotrade import opportunity as op
from algotrade.clock import IST, FakeClock
from algotrade.config import AppConfig
from algotrade.opportunity_scan import DEPTH, MARGIN, KitePrices
from algotrade.scanners import bars as B
from algotrade.scanners import kinds as K
from algotrade.scanners.kinds import KINDS, Kind, Param, Stock
from algotrade.scanners.pipeline import Step, run, timeframes

INTERVALS = {"2minute": 2, "5minute": 5, "15minute": 15, "30minute": 30, "60minute": 60, "4hour": 240, "day": 1440, "week": 10080}
HOLIDAY = date(2026, 10, 2)    # a Friday
MONDAY_OFF = date(2026, 11, 16)  # Kite stamps that week with Tuesday
MUHURAT = date(2026, 11, 8)    # a Sunday with an hour of trading, 13:45-14:45
FIRST, LAST = date(2026, 8, 3), date(2026, 12, 16)  # LAST is a Wednesday
TOKENS = {"NIFTY 50": 1, "AAA": 2, "BBB": 3}
NO_CLOSING = date(2026, 12, 14)  # BBB has nothing from 15:15 on, as on many days of 2026
HOLE = (date(2026, 12, 15), 11 * 60)  # BBB has nothing from 11:00 to 11:05


def trading_days() -> list[date]:
    d, out = FIRST, []
    while d <= LAST:
        if d.weekday() < 5 and d not in (HOLIDAY, MONDAY_OFF):
            out.append(d)
        d += timedelta(days=1)
    return out


def minutes_of(token: int) -> dict[date, dict[int, tuple]]:
    """day -> minutes since 09:15 -> (open, high, low, close, volume)."""
    rnd, price, out = random.Random(token), 100.0 * token, {}
    for d in sorted([*trading_days(), MUHURAT]):
        span = range(270, 330) if d == MUHURAT else range(375)
        day = out[d] = {}
        for m in span:
            if token == 3 and ((d == NO_CLOSING and m >= 360) or (d, m - m % 5 + 555) == HOLE):
                continue
            o = price
            price = max(1.0, price + rnd.gauss(0, 0.2))
            day[m] = (o, max(o, price) + rnd.random() * .1, min(o, price) - rnd.random() * .1, price, 0 if token == 1 else rnd.randint(100, 900))
    return out


DATA = {t: minutes_of(t) for t in TOKENS.values()}


def at(d: date, m: int) -> datetime:
    return datetime.combine(d, time(9, 15), IST) + timedelta(minutes=m)


def combine(rows: list[tuple]) -> tuple:
    return rows[0][0], max(r[1] for r in rows), min(r[2] for r in rows), rows[-1][3], sum(r[4] for r in rows)


@lru_cache(maxsize=None)
def kite_candles(token: int, minutes: int, now: datetime, factor: float = 1) -> list[tuple[datetime, tuple]]:
    """What Kite answers: every candle that has started, with the minutes that have ended."""
    groups: dict[datetime, list[tuple]] = {}
    firsts: dict[date, date] = {}
    for d in sorted(DATA[token]):
        firsts.setdefault(d - timedelta(days=d.weekday()), d)
    today = now.date()
    for d, day in DATA[token].items():
        if d > today:
            break
        ended = (now.hour * 60 + now.minute - 555) if d == today else 10 ** 6  # minutes that have ended
        if minutes == 10080:  # stamped with the week's first trading day
            whole = datetime.combine(firsts[d - timedelta(days=d.weekday())], time(), IST)
        elif minutes == 1440:
            whole = datetime.combine(d, time(), IST)
        else:
            whole = None
        for m, c in sorted(day.items()):
            if m + 1 > ended:
                break
            groups.setdefault(whole or at(d, m - m % minutes), []).append(c)
    return [(k, tuple(x * factor for x in combine(g)[:4]) + (combine(g)[4],)) for k, g in sorted(groups.items())]


class FakeKite:
    def __init__(self, clock):
        self.clock, self.asked, self.factor = clock, [], 1

    def instruments(self, exchange):
        if exchange == "NFO":
            return [{"name": n, "segment": "NFO-FUT"} for n in ("AAA", "BBB")]
        return [{"instrument_token": i, "tradingsymbol": s, "exchange": exchange, "segment": "INDICES" if i == 1 else "NSE",
                 "instrument_type": "EQ", "lot_size": 1, "tick_size": 0.05, "name": s, "expiry": "", "strike": 0}
                for s, i in TOKENS.items()]

    def historical_data(self, token, start, end, interval):
        self.asked.append((token, interval, start, end))
        now = self.clock.now()
        return [dict(zip(("open", "high", "low", "close", "volume"), c), date=k)
                for k, c in kite_candles(token, INTERVALS[interval], now, self.factor) if start <= k <= min(end, now)]


@pytest.fixture
def kite(monkeypatch, tmp_path):
    monkeypatch.setattr("algotrade.opportunity_scan.PAUSE", 0)
    monkeypatch.setattr("algotrade.opportunity_scan.sleep", lambda s: None)
    k = FakeKite(FakeClock(datetime.combine(LAST, time(11, 7), IST)))
    k.cfg = AppConfig(data_dir=str(tmp_path / "data"))
    return k


@pytest.fixture
def probe(monkeypatch):
    """A scanner that keeps the candles it was given."""
    seen = {}

    def measure(s: Stock, p: dict):
        seen[(s.symbol, p["timeframe"])] = (B.history(s, False, p["timeframe"]), s)
        return 1.0
    monkeypatch.setitem(KINDS, "probe", Kind("probe", "Probe", "", "", (K._timeframe(),), measure, lambda p: "probe", lambda x, p: True))
    return seen


def open_run(kite, day=None, prices=None):
    prices = prices or KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    return prices.open(["NSE:AAA", "NSE:BBB"], day)


def steps(*saved: tuple[str, dict]) -> list[Step]:
    return [Step.of({"id": str(n), "name": str(n), "kind": k, "params": p}) for n, (k, p) in enumerate(saved)]


def expected(token: int, tf: str, moment: datetime, day: date) -> list[tuple]:
    """Kite's candles of ``tf`` that had ended by ``moment``, without Muhurat's, (start, ohlcv)."""
    minutes = B.TIMEFRAMES[tf]
    out = []
    for k, c in kite_candles(token, minutes, moment):
        if minutes == 10080:
            k = k - timedelta(days=k.weekday())
        from algotrade.marketdata.candles import bucket_end
        if bucket_end(k, minutes) <= moment and k.date() <= day and (minutes == 10080 or k.date() != MUHURAT):
            out.append((k, c))
    return out


def asked(kite) -> set[tuple[int, str]]:
    return {(t, i) for t, i, _, _ in kite.asked}


# ------------------------------------------------------------------ fetching
def test_each_timeframe_is_fetched_at_its_own_interval_once_per_stock_and_is_what_kite_gave(kite, probe):
    tfs = ("2m", "5m", "30m", "1h", "4h", "1d", "1w")
    r = run(open_run(kite), steps(*[("probe", {"timeframe": tf}) for tf in tfs]))
    assert r["failed"] == []
    want = {(t, i) for t in TOKENS.values() for i in ("2minute", "5minute", "15minute", "30minute", "60minute", "4hour", "day", "week")}
    assert asked(kite) == want
    for interval in ("2minute", "day"):  # NIFTY once per timeframe, not once per scanner or per stock
        assert sum(1 for t, i, _, _ in kite.asked if (t, i) == (1, interval)) == (2 if interval == "2minute" else 1)
    moment = kite.clock.now()
    for tf in tfs:
        h, _ = probe[("AAA", tf)]
        got = [(datetime.fromisoformat(b.start), (b.open, b.high, b.low, b.close, b.volume)) for b in h.days]
        first = datetime.combine(LAST - timedelta(days=DEPTH[tf] + MARGIN), time(), IST)
        assert got == [x for x in expected(2, tf, moment, LAST) if x[0] >= first - timedelta(days=6 if tf == "1w" else 0)], tf
        assert all(b.end <= f"{moment:%Y-%m-%dT%H:%M:%S}+05:30" for b in h.days)


def test_fifteen_minutes_come_from_the_history_every_run_has(kite, probe):
    assert timeframes(steps(("probe", {"timeframe": "15m"}), ("sma", {"timeframe": "15m"}))) == []
    run(open_run(kite), steps(("probe", {"timeframe": "15m"})))
    assert {i for _, i in asked(kite)} == {"15minute"}


def test_what_each_kind_needs(kite):
    got = timeframes(steps(("sma", {}), ("failed_breakout", {"timeframe": "5"}), ("market_structure", {"timeframe": "240"}),
                           ("consolidation", {"timeframe": "1h"}), ("consolidation", {"timeframe": "1w", "volume_dominance": False,
                                                                                      "volume_distribution": False, "alignment": "any",
                                                                                      "min_dominance": "any"}),
                           ("price", {"min": 1})))
    assert got == ["5m", "1h", "4h", "1d", "1w"]  # consolidation on 1h estimates volume from 5 minutes


# --------------------------------------------------------------- look-ahead
def test_a_live_run_uses_only_candles_that_had_ended_and_the_freshest_price(kite, probe):
    run(open_run(kite), steps(("probe", {"timeframe": "2m"}), ("probe", {"timeframe": "1d"}), ("probe", {"timeframe": "1w"})))
    two, s = probe[("AAA", "2m")]
    assert two.days[-1].start == f"{LAST}T11:05:00+05:30" and two.days[-1].end == f"{LAST}T11:07:00+05:30"
    assert not two.final or two.days[-1].key == f"{LAST}T11:05"
    assert s.last == (f"{LAST}T11:07:00+05:30", two.days[-1].close, "2m")  # fresher than 15 minutes' 11:00
    day, _ = probe[("AAA", "1d")]
    assert day.days[-1].key == str(LAST - timedelta(days=1)) and day.age(len(day.days) - 1) == 1
    week, _ = probe[("AAA", "1w")]
    assert week.days[-1].key == str(LAST - timedelta(days=LAST.weekday() + 7)) and not week.final  # this week isn't over


def test_a_past_day_sees_nothing_after_its_close(kite, probe):
    day = date(2026, 12, 9)  # a Wednesday: its week isn't over at its close
    run(open_run(kite, day), steps(*[("probe", {"timeframe": tf}) for tf in ("5m", "1d", "1w")]), day)
    close = f"{day}T15:30:00+05:30"
    for tf in ("5m", "1d", "1w"):
        h, s = probe[("AAA", tf)]
        assert h.days[-1].end <= close and all(r[1] <= close for r in s.native[tf][0])
        got = [(datetime.fromisoformat(b.start), b.close) for b in h.days]
        assert got == [(k, c[3]) for k, c in expected(2, tf, datetime.combine(day, time(15, 30), IST), day)][-len(got):]
    assert probe[("AAA", "5m")][0].days[-1].end == close and probe[("AAA", "1d")][0].days[-1].key == str(day)
    assert probe[("AAA", "1w")][0].days[-1].key == "2026-11-30"


def test_the_candle_still_forming_is_provisional_and_only_on_a_live_run(kite):
    r = open_run(kite)
    rows = r.series("NSE:AAA", "1h", forming=True)
    assert rows[-1][0] == f"{LAST}T10:15:00+05:30" and rows[-1][7] is False  # hours start at 09:15, 10:15, ...
    stock = Stock("AAA", {}, {}, str(LAST), 8, market=K.Market(as_of=kite.clock.now()), native={"1h": (rows, rows)})
    h = B.history(stock, True, "1h")
    assert h.final and h.days[-1].provisional and h.age(len(h.days) - 1) == 0
    past = Stock("AAA", {}, {}, str(LAST), 8, market=K.Market(as_of=kite.clock.now(), historical=True), native={"1h": (rows, rows)})
    assert all(r[7] for r in past.native["1h"][0])


# ---------------------------------------------------------------- calendar
def test_the_closing_session_may_be_missing_but_a_hole_is_a_gap(kite, probe):
    run(open_run(kite), steps(("probe", {"timeframe": "5m"})))
    h, _ = probe[("BBB", "5m")]
    keys = [b.key for b in h.days]
    assert f"{NO_CLOSING}T15:10" in keys and f"{NO_CLOSING}T15:15" not in keys
    after_close = keys.index(f"{NO_CLOSING}T15:10") + 1
    assert after_close not in h.gaps  # the next day's first candle follows on
    hole = keys.index(f"{HOLE[0]}T11:05")
    assert f"{HOLE[0]}T11:00" not in keys and hole in h.gaps


def test_muhurat_trading_is_no_session_and_weeks_start_on_monday(kite, probe):
    run(open_run(kite), steps(("probe", {"timeframe": "1d"}), ("probe", {"timeframe": "1h"}), ("probe", {"timeframe": "1w"})))
    assert str(MUHURAT) not in probe[("AAA", "1d")][0].sessions
    assert not any(k.startswith(str(MUHURAT)) for k in probe[("AAA", "1h")][0].sessions)
    week, _ = probe[("AAA", "1w")]
    holiday_week = str(HOLIDAY - timedelta(days=4))
    assert all(date.fromisoformat(b.key).weekday() == 0 for b in week.days) and holiday_week in week.sessions
    assert next(b for b in week.days if b.key == holiday_week).span == 4  # Friday was a holiday
    tuesday = next(b for b in week.days if b.key == str(MONDAY_OFF))
    assert tuesday.start == f"{MONDAY_OFF}T00:00:00+05:30" and tuesday.end == f"{MONDAY_OFF + timedelta(days=4)}T15:30:00+05:30"


def test_four_hours_fetched_equal_four_hours_built_from_fifteen_minutes(kite, probe):
    run(open_run(kite), steps(("probe", {"timeframe": "4h"})))
    native, s = probe[("AAA", "4h")]
    built = B.history(Stock("AAA", s.days, s.index, s.date, s.upto, market=s.market), False, "4h")
    assert [(b.key, b.close) for b in native.days] == [(b.key, b.close) for b in built.days][-len(native.days):]
    assert {b.key[11:] for b in native.days} == {"09:15", "13:15"}


# ------------------------------------------------------------------ caching
def test_later_runs_ask_only_for_what_is_new(kite, probe):
    prices = KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    saved = steps(("probe", {"timeframe": "5m"}), ("probe", {"timeframe": "1d"}))
    first = run(open_run(kite, prices=prices), saved)
    kept = Path(kite.cfg.data_dir) / "history-5m" / "AAA.json.gz"
    with gzip.open(kept, "rt", encoding="utf-8") as fh:
        rows = json.load(fh)["candles"]
    assert rows and max(r[0] for r in rows) < str(LAST)  # only days that are over
    kite.asked.clear()
    kite.clock.advance(minutes=10)
    restarted = KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    second = run(open_run(kite, prices=restarted), saved)
    days = [(t, i) for t, i, _, _ in kite.asked if i == "day"]
    assert days == [(1, "day")]  # NIFTY only: no stock can have a new completed day before the close
    fives = [s.date() for t, i, s, _ in kite.asked if i == "5minute"]
    assert len(fives) == 3 and all(d == LAST - timedelta(days=1) for d in fives)  # from the last kept day on
    assert first["passed"] and second["passed"]
    h, _ = probe[("AAA", "5m")]
    assert [b.close for b in h.days] == [c[3] for _, c in expected(2, "5m", kite.clock.now(), LAST)][-len(h.days):]


def test_a_split_loads_everything_again(kite, probe):
    prices = KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    saved = steps(("probe", {"timeframe": "30m"}))
    run(open_run(kite, prices=prices), saved)
    kite.asked.clear()
    kite.factor = 0.5  # Kite adjusts every past price
    kite.clock.advance(minutes=30)
    run(open_run(kite, prices=prices), saved)
    starts = sorted(s.date() for t, i, s, _ in kite.asked if (t, i) == (2, "30minute"))
    assert starts[0] == LAST - timedelta(days=DEPTH["30m"] + MARGIN)
    h, _ = probe[("AAA", "30m")]
    assert h.days[0].close == pytest.approx(expected(2, "30m", kite.clock.now(), LAST)[-len(h.days)][1][3] * 0.5)


def test_a_past_day_already_kept_needs_no_request(kite, probe):
    prices = KitePrices(kite.cfg, kite.clock, lambda cfg: kite, pause_in_market_hours=0)
    saved = steps(("probe", {"timeframe": "1h"}), ("probe", {"timeframe": "1w"}))
    run(open_run(kite, prices=prices), saved)
    kite.asked.clear()
    run(open_run(kite, date(2026, 12, 9), prices=prices), saved, date(2026, 12, 9))
    assert asked(kite) == set()  # its 15 minutes are kept too


# ------------------------------------------------------------- real kinds
def test_an_old_saved_scanner_reads_fetched_daily_candles(kite):
    above, below = steps(("sma", {"days": 10}), ("sma", {"days": 10, "side": "below"}))
    assert above.params["timeframe"] == "1d"
    r = run(open_run(kite), [above])
    if not any(p["symbol"] == "AAA" for p in r["passed"]):
        r = run(open_run(kite), [below])
    assert (2, "day") in asked(kite)
    closes = [c[3] for _, c in expected(2, "1d", kite.clock.now(), LAST)][-10:]
    price = kite_candles(2, 15, kite.clock.now())[-2][1][3]  # 10:45-11:00, the last 15 minutes that ended
    [aaa] = [p for p in r["passed"] if p["symbol"] == "AAA"]
    assert aaa["values"]["0"]["value"] == pytest.approx((price / (sum(closes) / 10) - 1) * 100)


def test_failed_breakout_reads_fetched_reaction_candles(kite):
    rows = [(f"{LAST}T{9 + (15 + 5 * i) // 60:02d}:{(15 + 5 * i) % 60:02d}:00+05:30",
             f"{LAST}T{9 + (20 + 5 * i) // 60:02d}:{(20 + 5 * i) % 60:02d}:00+05:30", 1, 2, 0.5, 1.5, 10, True) for i in range(6)]
    s = Stock("AAA", {str(LAST): {0: (1, 2, 0.5, 1.5, 10)}}, {}, str(LAST), 1, native={"5m": (rows, rows)})
    assert sorted(K._today(s, 5)) == list(range(6))


def test_volume_of_a_fetched_candle_comes_from_the_shorter_ones_inside_it():
    def row(start: str, minutes: int, v: float) -> tuple:
        a = datetime.fromisoformat(f"{LAST}T{start}:00+05:30")
        return (a.isoformat(), (a + timedelta(minutes=minutes)).isoformat(), 10, 11, 9, 10.5, v, True)
    hour = [row("09:15", 60, 1200)]
    fives = [row(f"{9 + (15 + 5 * i) // 60:02d}:{(15 + 5 * i) % 60:02d}", 5, 100) for i in range(12)]
    s = Stock("AAA", {}, {}, str(LAST), 25, native={"1h": (hour, hour), "5m": (fives, fives)})
    [bar] = B.history(s, False, "1h").days
    rows, ok = B.inside(s, bar, "5m")
    assert len(rows) == 12 and ok and sum(r[4] for r in rows) == 1200
    s = Stock("AAA", {}, {}, str(LAST), 25, native={"1h": (hour, hour), "5m": (fives[:5] + fives[6:], fives)})
    assert B.inside(s, B.history(s, False, "1h").days[0], "5m")[1] is False  # one is missing


# ------------------------------------------------------------- time of day
def test_a_past_day_at_a_time_sees_only_what_had_ended_by_then(kite, probe):
    from algotrade.scanners.pipeline import run as run_at
    day = date(2026, 12, 9)
    r = run_at(open_run(kite, day), steps(*[("probe", {"timeframe": tf}) for tf in ("2m", "15m", "1h", "1d", "1w")]), day,
               at=time(11, 7))
    assert (r["date"], r["until"]) == (str(day), "11:07")
    moment = datetime.combine(day, time(11, 7), IST)
    two, s = probe[("AAA", "2m")]
    assert two.days[-1].end == f"{day}T11:07:00+05:30"
    assert max(s.today) == 6 and s.last == (f"{day}T11:07:00+05:30", two.days[-1].close, "2m")  # 15 minutes until 11:00
    hour, _ = probe[("AAA", "1h")]
    assert hour.days[-1].key == f"{day}T09:15" and not hour.final  # 10:15-11:15 has not ended
    for tf in ("2m", "1h", "1d", "1w"):
        h, s = probe[("AAA", tf)]
        assert all(r[1] <= f"{day}T11:07:00+05:30" for r in s.native[tf][0])  # nothing later, not even forming
        got = [(datetime.fromisoformat(b.start), b.close) for b in h.days]
        assert got == [(k, c[3]) for k, c in expected(2, tf, moment, day)][-len(got):], tf
    assert probe[("AAA", "1d")][0].days[-1].key == "2026-12-08"


def test_today_at_an_earlier_time_ignores_what_came_after(kite, probe):
    from algotrade.scanners.pipeline import run as run_at
    r = run_at(open_run(kite), steps(("probe", {"timeframe": "5m"}), ("probe", {"timeframe": "1h"})), at=time(10, 0))
    assert (r["date"], r["until"]) == (str(LAST), "10:00")
    five, s = probe[("AAA", "5m")]
    assert five.days[-1].end == f"{LAST}T10:00:00+05:30" and s.market.historical and s.market.quotes is None
    hour, _ = probe[("AAA", "1h")]
    assert hour.days[-1].key == f"{LAST - timedelta(days=1)}T15:15"  # 09:15-10:15 had not ended
    assert not any(r[0] > f"{LAST}T10:00" for r in s.native["1h"][0])


def test_the_time_asked_for_is_checked():
    from types import SimpleNamespace

    from algotrade.opportunity_scan import ScanError
    from algotrade.scanners.pipeline import PipelineJob, moment
    job = SimpleNamespace(clock=FakeClock(datetime.combine(LAST, time(11, 7), IST)))
    assert PipelineJob.at(job, {}, None) is None
    assert PipelineJob.at(job, {"time": "11:07"}, None) == time(11, 7)
    assert PipelineJob.at(job, {"time": "15:30"}, date(2026, 12, 9)) == time(15, 30)
    for bad in ("11:08", "9:00", "09:00", "15:31", "noon", "11:07:30"):
        with pytest.raises(ValueError):
            PipelineJob.at(job, {"time": bad}, None if bad == "11:08" else date(2026, 12, 9))
    index = {"2026-12-09": {q: (1, 1, 1, 1, 0) for q in range(25)}}
    assert moment(index, date(2026, 12, 9), time(11, 7)) == ("2026-12-09", 7)
    assert moment(index, date(2026, 12, 9), time(15, 30)) == ("2026-12-09", 25)
    with pytest.raises(ScanError, match="09:30"):
        moment(index, date(2026, 12, 9), time(9, 20))
