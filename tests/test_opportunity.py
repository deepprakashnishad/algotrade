"""Opportunity Scanner on made-up prices: no look-ahead, its conditions, and the command line."""
from __future__ import annotations

import ast
import csv
import random
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from algotrade import __main__
from algotrade import opportunity as op
from algotrade.clock import IST
from algotrade.models import Candle


def prices(seed: int, days: int = 230, candles: int = 25) -> dict:
    rng, p, out, d = random.Random(seed), 1000.0, {}, date(2024, 1, 1)
    while len(out) < days:
        if d.weekday() < 5:
            p *= 1 + rng.gauss(0, .005)
            day = {}
            for q in range(candles):
                o, p = p, p * (1 + rng.gauss(0, .002))
                day[q] = (o, max(o, p) * 1.0005, min(o, p) * .9995, p, rng.randint(500, 1500))
            out[d.isoformat()] = day
        d += timedelta(days=1)
    return out


STOCK, INDEX = prices(1), prices(2)
LAST = list(STOCK)[-1]


def cut(days: dict, date_: str, candles: int) -> dict:
    """What is known on that day after so many candles."""
    return {d: ({q: c for q, c in day.items() if q < candles} if d == date_ else day) for d, day in days.items() if d <= date_}


@pytest.mark.parametrize("at", op.TIMES)
def test_reading_is_the_same_before_and_after_the_rest_of_the_day_is_known(at):
    k = op.TIMES[at]
    later = op.observe("X", STOCK, INDEX, at)
    for then in later[::9]:
        now = op.observe("X", cut(STOCK, then.date, k), cut(INDEX, then.date, k), at)[-1]
        assert now.further is None and now.big is None and then.further is not None
        assert (now.date, now.conditions, now.narrow, now.usual) == (then.date, then.conditions, then.narrow, then.usual)


def test_further_move_is_measured_from_the_next_open_until_three():
    r = op.observe("X", STOCK, INDEX, "11:15")[-1]
    day = STOCK[r.date]
    assert r.further == pytest.approx(abs(day[22][3] / day[8][0] - 1))
    assert r.usual == pytest.approx(sum(abs(STOCK[d][22][3] / STOCK[d][8][0] - 1) for d in list(STOCK)[-21:-1]) / 20)


def changed(day: dict, factor: float = 1.0, volume: float = 1.0) -> dict:
    return {q: (*(x * factor for x in c[:4]), c[4] * volume) for q, c in day.items()}


def test_active_day_has_more_conditions_whichever_way_it_moves():
    plain = op.observe("X", STOCK, INDEX, "11:15")[-1]
    up, down = (op.observe("X", STOCK | {LAST: changed(STOCK[LAST], f, 5)}, INDEX, "11:15")[-1] for f in (1.08, .92))
    for r in (up, down):
        assert r.conditions[op.VOLUME] and r.conditions[op.GAP] and r.conditions[op.MOVE]
        assert r.count >= plain.count and r.chance >= plain.chance and r.expected >= plain.expected


def test_index_move_is_counted_only_where_it_was_validated():
    assert op.INDEX_MOVE not in op.observe("X", STOCK, INDEX, "11:15")[-1].conditions
    for at in ("09:45", "13:15"):
        moved = INDEX | {LAST: changed(INDEX[LAST], 1.06)}
        assert op.observe("X", STOCK, moved, at)[-1].conditions[op.INDEX_MOVE]
    assert op.observe("X", STOCK, {}, "11:15") and not op.observe("X", STOCK, {}, "09:45")


def test_days_that_cannot_be_judged():
    assert not op.observe("X", dict(list(STOCK.items())[:150]), INDEX, "11:15")  # too little history
    hole = {q: c for q, c in STOCK[LAST].items() if q != 3}
    assert op.observe("X", STOCK | {LAST: hole}, INDEX, "11:15")[-1].date != LAST
    split = STOCK | {LAST: changed(STOCK[LAST], .5)}
    assert op.observe("X", split, INDEX, "11:15")[-1].date != LAST
    found, skipped = op.scan({"GOOD": STOCK, "HOLE": STOCK | {LAST: hole}}, INDEX, LAST, "11:15")
    assert [r.symbol for r in found] == ["GOOD"] and skipped == ["HOLE"]


def test_days_that_end_at_1515_count_as_complete():
    short = {d: {q: c for q, c in day.items() if q < 24} for d, day in STOCK.items()}
    assert op.observe("X", short, INDEX, "11:15")[-1].further is not None


def test_unfinished_bad_and_off_grid_candles_are_dropped():
    def candle(h, m, price=100.0, complete=True):
        return Candle(1, 15, datetime(2024, 1, 1, h, m, tzinfo=IST), price, price, price, price, 5, complete)
    got = op.by_day([candle(9, 15), candle(9, 30, 0.0), candle(9, 45, complete=False), candle(14, 20)])
    assert got == {"2024-01-01": {0: (100, 100, 100, 100, 5)}}


def test_latest_moment_waits_for_completed_candles():
    today = cut(INDEX, LAST, 9)
    assert op.latest(today) == (LAST, "11:15")
    assert op.latest(today, at="09:45") == (LAST, "09:45")
    assert op.latest(cut(INDEX, LAST, 1))[0] < LAST
    with pytest.raises(ValueError, match="no completed candles"):
        op.latest(today, LAST, "13:15")


def test_table_is_complete_and_narrow_days_have_lower_chances():
    for at in op.TIMES:
        normal, narrow = op.TABLE[at, False], op.TABLE[at, True]
        assert len(normal) == len(narrow) == op.CAP + 1
        assert [c for c, _ in normal] == sorted(c for c, _ in normal)
        assert all(a > b for (a, _), (b, _) in zip(normal, narrow))


def test_it_is_not_connected_to_trading():
    root = Path(op.__file__).parent
    names = {n.name for x in ast.walk(ast.parse(Path(op.__file__).read_text(encoding="utf-8"))) if isinstance(x, ast.Import) for n in x.names}
    names |= {("." * x.level) + (x.module or "") for x in ast.walk(ast.parse(Path(op.__file__).read_text(encoding="utf-8"))) if isinstance(x, ast.ImportFrom)}
    assert names == {"__future__", "bisect", "csv", "collections", "dataclasses", "pathlib"}
    users = {p.name for p in root.rglob("*.py") if re.search(r"import opportunity|[.]opportunity import", p.read_text(encoding="utf-8"))}
    assert users == {"__main__.py", "opportunity_scan.py", "kinds.py", "pipeline.py"}
    users = {p.name for p in root.rglob("*.py") if re.search(r"opportunity_scan import", p.read_text(encoding="utf-8"))}
    assert users == {"__main__.py", "dashboard.py", "store.py", "pipeline.py"}


def save(folder: Path, name: str, days: dict, step: int = 15) -> None:
    with open(folder / f"{name}.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow("date open high low close volume".split())
        for d, day in days.items():
            for q, c in day.items():
                w.writerow([(datetime.fromisoformat(d).replace(hour=9, minute=15, tzinfo=IST) + timedelta(minutes=step * q)).isoformat(), *c])


def test_command_line(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.toml"
    config.write_text('mode = "paper"\n', encoding="utf-8")
    folder = tmp_path / "csv"
    folder.mkdir()
    for name, days in (("NIFTY_50", INDEX), ("AAA", STOCK), ("BBB", prices(3))):
        save(folder, name, days)
    args = ["scan", "--config", str(config), "--csv-dir", str(folder)]
    __main__.main([*args, "--at", "11:15"])
    out = capsys.readouterr().out
    assert f"{LAST} 11:15" in out and "AAA" in out and "BBB" in out and "No direction" in out
    __main__.main([*args, "--symbols", "BBB"])
    out = capsys.readouterr().out
    assert "13:15" in out and "AAA" not in out
    with pytest.raises(SystemExit, match="No file"):
        __main__.main([*args, "--symbols", "CCC"])
    with pytest.raises(SystemExit, match="no completed candles"):
        __main__.main([*args, "--date", "2020-01-01"])


def test_one_minute_files_are_refused(tmp_path):
    save(tmp_path, "X", dict(list(STOCK.items())[:2]), step=1)
    with pytest.raises(ValueError, match="15-minute"):
        op.load_csv(tmp_path / "X.csv")
