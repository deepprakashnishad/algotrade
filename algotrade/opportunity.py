"""Opportunity Scanner, ARCHIVED: which stocks are likely to move more than usual until 15:00.

An audit on 182 other stocks (research/opportunity_audit) found that it does not rank stocks
better than simple baselines. Don't use it as an input to a strategy or a pipeline, and don't tune it.

It estimates the SIZE of the rest of the day's move, never its direction. It is not a strategy:
it gives no signal, places no order and nothing in the trading loop uses it. Only conditions
that held in the signal study on 2015-2021 and again on 2021-2026 are counted; see
docs/opportunity-scanner.md.

``observe`` is used both for the live scan and for the calibration
(research/opportunity_scanner/calibrate.py), so the table describes what the scan really does.
"""

from __future__ import annotations

import bisect
import csv
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

INDEX = "NSE:NIFTY 50"
TIMES = {"09:45": 2, "11:15": 8, "13:15": 16}  # decision time -> completed 15-minute candles
EXIT = 22            # the move is measured from the next candle's open to the close at 15:00
WHOLE_DAY = 24       # candles until 15:15: NSE ended continuous trading there for some months of 2026
LOOKBACK, LEAST, TOP = 250, 100, 0.80
USUAL_DAYS, BIG = 20, 2.0
HISTORY_DAYS = 560   # calendar days to load: 250 judged days, 61 before them, holidays

VOLUME, RANGE, GAP, MOVE, INDEX_MOVE, YESTERDAY, NARROW = (
    "relative volume", "range so far", "size of gap", "size of day move", "index: size of move",
    "yesterday's range", "narrow last 5 days")
RAISING = (VOLUME, RANGE, GAP, MOVE, INDEX_MOVE, YESTERDAY)
# The index's move was not validated at 11:15, so it isn't counted there.
COUNTED = {t: tuple(c for c in RAISING if not (t == "11:15" and c == INDEX_MOVE)) for t in TIMES}
ARCHIVED = ("Archived on 17 December 2026: on 182 other stocks it did not rank stocks consistently better "
            "than simple baselines. Don't base decisions on it.")
CAP = 4              # 4 or more conditions are one group

# (time, narrow last 5 days) -> for 0, 1, 2, 3, 4+ conditions: (chance of a big move, mean move / usual move).
# 24 stocks, September 2015 to November 2021. Made by calibrate.py.
TABLE: dict[tuple[str, bool], list[tuple[float, float]]] = {
    ("09:45", False): [(0.107, 0.95), (0.131, 1.04), (0.155, 1.13), (0.191, 1.25), (0.239, 1.44)],
    ("09:45", True): [(0.079, 0.86), (0.093, 0.93), (0.129, 1.03), (0.164, 1.17), (0.168, 1.13)],
    ("11:15", False): [(0.117, 0.96), (0.142, 1.06), (0.159, 1.15), (0.198, 1.29), (0.250, 1.53)],
    ("11:15", True): [(0.094, 0.89), (0.121, 0.98), (0.128, 0.99), (0.137, 1.12), (0.169, 1.28)],
    ("13:15", False): [(0.119, 0.96), (0.144, 1.06), (0.157, 1.12), (0.183, 1.25), (0.235, 1.47)],
    ("13:15", True): [(0.099, 0.89), (0.107, 0.91), (0.137, 1.06), (0.155, 1.08), (0.194, 1.29)],
}
BASE = {"09:45": 0.133, "11:15": 0.138, "13:15": 0.141}  # over all readings


def _mean(x) -> float:
    return sum(x) / len(x)


@dataclass(frozen=True)
class Reading:
    """One stock, one day, one decision time. Moves are fractions of the price, without a sign."""
    symbol: str
    date: str
    time: str
    conditions: dict[str, bool]   # the counted ones
    narrow: bool
    usual: float                  # mean move from this time to 15:00 on the last 20 days
    further: float | None         # what followed; None while the day isn't over

    @property
    def count(self) -> int:
        return sum(self.conditions.values())

    @property
    def big(self) -> bool | None:
        return None if self.further is None else self.further >= BIG * self.usual

    @property
    def chance(self) -> float:
        return TABLE[self.time, self.narrow][min(self.count, CAP)][0]

    @property
    def expected(self) -> float:
        """Mean further move of such days, scaled to this stock. A mean, not a likely value: only
        about 37% of moves reach it."""
        return TABLE[self.time, self.narrow][min(self.count, CAP)][1] * self.usual


# ------------------------------------------------------------------------ data
def by_day(candles) -> dict[str, dict[int, tuple]]:
    """15-minute candles -> date -> index since 09:15 -> (open, high, low, close, volume).
    Left out: unfinished candles, a zero price (bad data), and special sessions off the 15-minute grid."""
    days: dict = defaultdict(dict)
    for c in candles:
        if c.complete and c.start.minute % 15 == 0 and min(c.open, c.high, c.low, c.close) > 0:
            days[c.start.date().isoformat()][_slot(c.start.hour, c.start.minute)] = (c.open, c.high, c.low, c.close, c.volume)
    return dict(sorted(days.items()))


def load_csv(path: Path) -> dict[str, dict[int, tuple]]:
    """The same from a 15-minute file with the columns date,open,high,low,close,volume."""
    days: dict = defaultdict(dict)
    off = total = 0
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            hour, minute = int(r["date"][11:13]), int(r["date"][14:16])
            total += 1
            if minute % 15:
                off += 1
                continue
            c = tuple(float(r[k]) for k in ("open", "high", "low", "close", "volume"))
            if min(c[:4]) > 0:
                days[r["date"][:10]][_slot(hour, minute)] = c
    if off * 10 > total:
        raise ValueError(f"{path}: the scanner needs 15-minute candles")
    return dict(sorted(days.items()))


def _slot(hour: int, minute: int) -> int:
    return (hour * 60 + minute - 555) // 15


class _Daily:
    """Close and true range of completed days."""

    def __init__(self, days: dict):
        self.dates = [d for d, c in days.items() if all(q in c for q in range(WHOLE_DAY))]
        full = [days[d] for d in self.dates]
        self.close = [c[max(c)][3] for c in full]
        ends = [(max(x[1] for x in c.values()), min(x[2] for x in c.values())) for c in full]
        self.range = [h - l if i == 0 else max(h, self.close[i - 1]) - min(l, self.close[i - 1])
                      for i, (h, l) in enumerate(ends)]


class _Past:
    """The stock's own last 250 values; the limit is read before today's value is added."""

    def __init__(self):
        self.queue, self.ordered = deque(), []

    def limit(self):
        return self.ordered[int(len(self.ordered) * TOP)] if len(self.ordered) >= LEAST else None

    def add(self, x):
        self.queue.append(x)
        bisect.insort(self.ordered, x)
        if len(self.queue) > LOOKBACK:
            self.ordered.pop(bisect.bisect_left(self.ordered, self.queue.popleft()))


# -------------------------------------------------------------------- readings
def observe(symbol: str, days: dict, index_days: dict, at: str) -> list[Reading]:
    """A reading for every day that can be judged at ``at``. Each uses completed earlier days and
    the candles of its own day that had ended by then, nothing later."""
    k, daily, index = TIMES[at], _Daily(days), _Daily(index_days)
    complete, names = set(daily.dates), (*COUNTED[at], NARROW)
    past = {n: _Past() for n in names}
    volumes, moves = deque(maxlen=USUAL_DAYS), deque(maxlen=USUAL_DAYS)
    out = []
    for date, c in days.items():
        i = bisect.bisect_left(daily.dates, date)
        over = date in complete
        further = abs(c[EXIT][3] / c[k][0] - 1) if over else None
        if all(q in c for q in range(k)):
            sizes = None
            if i >= 61 and len(moves) == USUAL_DAYS and _mean(volumes) > 0 and _mean(moves) > 0:
                sizes = _sizes(c, daily, i, k, _mean(volumes), index_days.get(date, {}), index,
                               bisect.bisect_left(index.dates, date), INDEX_MOVE in names)
            if sizes:
                limits = {n: past[n].limit() for n in names}
                if None not in limits.values():
                    true = {n: sizes[n] > limits[n] for n in names}
                    out.append(Reading(symbol, date, at, {n: true[n] for n in COUNTED[at]}, true[NARROW], _mean(moves), further))
                if over:
                    for n in names:
                        past[n].add(sizes[n])
        if over:
            volumes.append(sum(c[q][4] for q in range(k)))
            moves.append(further)
    return out


def _sizes(c, daily, i, k, usual_volume, x, index, j, with_index) -> dict | None:
    last = daily.close[i - 1]
    if abs(c[0][0] / last - 1) >= 0.2:  # a split or bonus that the history doesn't reflect yet
        return None
    atr = _mean(daily.range[i - 14:i])
    sizes = {
        VOLUME: sum(c[q][4] for q in range(k)) / usual_volume,
        RANGE: (max(c[q][1] for q in range(k)) - min(c[q][2] for q in range(k))) / atr,
        GAP: abs(c[0][0] - last) / atr,
        MOVE: abs(c[k - 1][3] - last) / atr,
        YESTERDAY: daily.range[i - 1] / atr,
        NARROW: -_mean(daily.range[i - 5:i]) / _mean(daily.range[i - 20:i])}
    if with_index:
        if j < 21 or k - 1 not in x:
            return None
        sizes[INDEX_MOVE] = abs(x[k - 1][3] - index.close[j - 1]) / _mean(index.range[j - 14:j])
    return sizes


# ------------------------------------------------------------------------ scan
def latest(index_days: dict, date: str | None = None, at: str | None = None) -> tuple[str, str]:
    """The day and decision time to scan: the last one whose candles have all ended."""
    for d in sorted(index_days, reverse=True):
        if date in (None, d):
            for t in sorted(TIMES, reverse=True):
                if at in (None, t) and all(q in index_days[d] for q in range(TIMES[t])):
                    return d, t
    raise ValueError(f"no completed candles{f' on {date}' if date else ''} until {at or min(TIMES)}")


def order(r: Reading) -> tuple:
    """The highest chance first; among equal ones the larger expected move."""
    return -r.chance, -r.expected, r.symbol


def scan(stocks: dict[str, dict], index_days: dict, date: str, at: str) -> tuple[list[Reading], list[str]]:
    """Readings of one moment, the highest chance first, and the stocks that can't be judged."""
    found = []
    for symbol, days in stocks.items():
        known = {d: c for d, c in days.items() if d <= date}
        found += [r for r in observe(symbol, known, index_days, at)[-1:] if r.date == date]
    found.sort(key=order)
    return found, sorted(set(stocks) - {r.symbol for r in found})


def text(readings: list[Reading], skipped: list[str], date: str, at: str) -> str:
    out = [f"Opportunity Scanner, {date} {at}: size of the move until 15:00, up or down",
           ARCHIVED, "",
           f"Big = at least {BIG:g} times the stock's usual move. On an average day the chance is {BASE[at]:.0%}.", "",
           f"{'Stock':<14}{'Chance of big':>14}{'Usual':>9}{'Expected':>10}{'Big from':>10}  Conditions"]
    for r in readings:
        names = [n for n, yes in r.conditions.items() if yes] + ([f"({NARROW}: lowers it)"] if r.narrow else [])
        out.append(f"{r.symbol:<14}{r.chance:>14.0%}{r.usual:>9.2%}{r.expected:>10.2%}{BIG * r.usual:>10.2%}  {', '.join(names) or '-'}")
    if skipped:
        out += ["", f"Not judged (too little history, a missing candle or a gap of 20%): {', '.join(skipped)}"]
    return "\n".join([*out, "", "No direction and no trade signal: in the study, size could be predicted, direction hardly."])
