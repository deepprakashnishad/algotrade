"""H1, the late-morning rule, its costs and its statistics. Frozen: see protocol.md.

Standard library only and nothing from the app, so that a later change of the app can't change
this test. 15-minute candles, index 0 = 09:15. The decision uses candles 0-7, which end at
11:15; the entry is the open of candle 8; the exit is the close of candle 22, at 15:00.
"""

from __future__ import annotations

import bisect
import csv
import math
import random
from collections import defaultdict, deque
from pathlib import Path

DECIDE, EXIT = 8, 22
LOOKBACK, LEAST, TOP = 250, 100, 0.80
NEEDED = 5
SEED = 20261217
CONDITIONS = ("relative volume", "range so far", "size of gap", "size of day move", "index: size of move",
              "straight path", "yesterday's range", "narrow last 5 days", "volatility above its 60-day level")


def mean(x):
    return sum(x) / len(x) if x else float("nan")


# ------------------------------------------------------------------------ data
def load(path: Path) -> dict[str, dict[int, tuple]]:
    """date -> candle index -> (open, high, low, close, volume). Candles with a zero price are bad data."""
    days = defaultdict(dict)
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            t = r["date"]
            c = tuple(float(r[k]) for k in ("open", "high", "low", "close", "volume"))
            if min(c[:4]) > 0:
                days[t[:10]][(int(t[11:13]) * 60 + int(t[14:16]) - 555) // 15] = c
    return dict(sorted(days.items()))


class History:
    """Completed days only: candles until 15:15, where NSE ended continuous trading for some months
    of 2026. A day joins after it has ended, so nothing here knows the future."""

    def __init__(self, days: dict):
        self.dates = [d for d, c in days.items() if all(q in c for q in range(24))]
        full = [days[d] for d in self.dates]
        self.close = [c[max(c)][3] for c in full]
        high, low = [max(x[1] for x in c.values()) for c in full], [min(x[2] for x in c.values()) for c in full]
        self.tr = [high[0] - low[0]] + [
            max(high[i] - low[i], abs(high[i] - self.close[i - 1]), abs(low[i] - self.close[i - 1]))
            for i in range(1, len(full))]
        self.volume = [sum(c[q][4] for q in range(DECIDE)) for c in full]

    def before(self, date: str) -> int:
        return bisect.bisect_left(self.dates, date)


class Past:
    """The stock's own last 250 values. The limit is read before today's value is added."""

    def __init__(self):
        self.queue, self.ordered = deque(), []

    def limit(self):
        return self.ordered[int(len(self.ordered) * TOP)] if len(self.ordered) >= LEAST else None

    def add(self, x):
        self.queue.append(x)
        bisect.insort(self.ordered, x)
        if len(self.queue) > LOOKBACK:
            self.ordered.pop(bisect.bisect_left(self.ordered, self.queue.popleft()))


# ------------------------------------------------------------------------ rule
def measure(days, hist, i, date, index_days, index_hist):
    """The nine sizes and the move since the open at 11:15, or None. ``i``: completed days before."""
    c, x = days[date], index_days.get(date, {})
    j = index_hist.before(date)
    if i < 61 or j < 21 or any(q not in c or q not in x for q in range(DECIDE)):
        return None
    last = hist.close[i - 1]
    usual = mean(hist.volume[i - 20:i])
    if abs(c[0][0] / last - 1) >= 0.2 or usual <= 0:
        return None
    atr = mean(hist.tr[i - 14:i]) / last
    index_last = index_hist.close[j - 1]
    index_atr = mean(index_hist.tr[j - 14:j]) / index_last
    now, opened = c[DECIDE - 1][3], c[0][0]
    path = abs(c[0][3] - opened) + sum(abs(c[q][3] - c[q - 1][3]) for q in range(1, DECIDE))
    sizes = (
        sum(c[q][4] for q in range(DECIDE)) / usual,
        (max(c[q][1] for q in range(DECIDE)) - min(c[q][2] for q in range(DECIDE))) / last / atr,
        abs(opened / last - 1) / atr,
        abs(now / last - 1) / atr,
        abs(x[DECIDE - 1][3] / index_last - 1) / index_atr,
        abs(now - opened) / path if path else 0.0,
        hist.tr[i - 1] / last / atr,
        -mean(hist.tr[i - 5:i]) / mean(hist.tr[i - 20:i]),
        atr / (mean(hist.tr[i - 60:i]) / last))
    return sizes, (now / opened - 1) / atr


def signals(symbol: str, days: dict, index_days: dict, index_hist: History) -> list[dict]:
    """One row per day that can be judged. ``side`` is 0 without a trade."""
    hist, out = History(days), []
    complete = set(hist.dates)
    past, move_past = [Past() for _ in CONDITIONS], Past()
    for date, c in days.items():
        i = hist.before(date)
        m = measure(days, hist, i, date, index_days, index_hist)
        if m is None:
            continue
        sizes, move = m
        limits, move_limit = [p.limit() for p in past], move_past.limit()
        if None not in limits and move_limit is not None and DECIDE in c:
            true = [x > q for x, q in zip(sizes, limits)]
            strong = abs(move) > move_limit and move != 0
            later = [q for q in c if DECIDE <= q <= EXIT]
            entry, exit_ = c[DECIDE][0], c[max(later)][3]
            x0, x1 = index_days[date].get(DECIDE), index_days[date].get(max(later))
            out.append({"symbol": symbol, "date": date, "count": sum(true), "true": true, "strong": strong,
                        "side": (1 if move > 0 else -1) if strong and sum(true) >= NEEDED else 0,
                        "entry": entry, "exit": exit_, "short_day": max(later) != EXIT,
                        "index": x1[3] / x0[0] - 1 if x0 and x1 else 0.0})
        if date in complete:
            for p, x in zip(past, sizes):
                p.add(x)
            move_past.add(abs(move))
    return out


# ----------------------------------------------------------------------- costs
def schedule(date: str | None) -> dict:
    """Rates as fractions. ``None``: the current ones. Sources and assumptions: protocol.md."""
    if date is None:
        return {"brokerage": .0003, "stt": .00025, "exchange": .0000307, "sebi": 10e-7, "tax": .18, "stamp": (.00003, 0)}
    d = date
    return {
        "brokerage": .0001 if d < "2020-04-01" else .0003, "stt": .00025,
        "exchange": .0000325 if d < "2021-01-01" else .0000345,
        "sebi": (20 if d < "2017-04-01" else 15 if d < "2019-04-01" else 10 if d < "2020-06-01" else
                 5 if d < "2021-04-01" else 10) * 1e-7,
        "tax": .14 if d < "2015-11-15" else .145 if d < "2016-06-01" else .15 if d < "2017-07-01" else .18,
        "stamp": (.00002, .00002) if d < "2020-07-01" else (.00003, 0)}


SPREAD = {"none": (0, 0), "base": (2, 1), "stress": (4, 2)}  # per side: bp of the price, but at least so many ticks


def net(row: dict, side: int, date: str | None = None, order: float = 20000.0, spread: str = "base") -> dict:
    """Result in bp of the entry price. Spread and slippage worsen both fills; fees follow from them."""
    s = schedule(date)
    bp, ticks = SPREAD[spread]
    worse = lambda p: max(p * bp / 1e4, ticks * 0.05)
    a, b = row["entry"], row["exit"]
    fill_in, fill_out = a + side * worse(a), b - side * worse(b)
    value_in, value_out = order, order * fill_out / fill_in
    buy, sell = (value_in, value_out) if side > 0 else (value_out, value_in)
    fees = min(value_in * s["brokerage"], 20) + min(value_out * s["brokerage"], 20)
    levies = (buy + sell) * (s["exchange"] + s["sebi"])
    total = fees + levies + (fees + levies) * s["tax"] + sell * s["stt"] + buy * s["stamp"][0] + sell * s["stamp"][1]
    gross = side * (b / a - 1) * 1e4
    filled = side * (fill_out / fill_in - 1) * 1e4
    charges = total / order * 1e4
    return {"gross": gross, "spread": gross - filled, "charges": charges, "net": filled - charges}


# ------------------------------------------------------------------ statistics
def bootstrap(values, dates, calendar, draws=10000, block=5, seed=SEED):
    """Means of resampled calendars: blocks of 5 consecutive trading days with all stocks in them."""
    total, count = defaultdict(float), defaultdict(int)
    for v, d in zip(values, dates):
        total[d] += v
        count[d] += 1
    n = len(calendar)
    pairs = [(sum(total[calendar[(i + k) % n]] for k in range(block)), sum(count[calendar[(i + k) % n]] for k in range(block)))
             for i in range(n)]
    rng, out = random.Random(seed), []
    for _ in range(draws):
        s = c = 0
        for _ in range(-(-n // block)):
            a, b = pairs[int(rng.random() * n)]
            s += a
            c += b
        if c:
            out.append(s / c)
    return sorted(out)


def clustered(values, keys) -> float:
    m, g = mean(values), defaultdict(float)
    for v, k in zip(values, keys):
        g[k] += v - m
    return sum(x * x for x in g.values()) * len(g) / max(1, len(g) - 1) / len(values) ** 2


def interval(values, dates, stocks, calendar) -> dict:
    """Three methods; ``lower`` is the lowest one-sided 95% bound of them."""
    m = mean(values)
    b = bootstrap(values, dates, calendar)
    day = math.sqrt(clustered(values, dates))
    single = sum((v - m) ** 2 for v in values) / len(values) ** 2
    both = math.sqrt(max(clustered(values, dates) + clustered(values, stocks) - single, clustered(values, dates)))
    return {"n": len(values), "mean": m, "low": b[int(len(b) * .025)], "high": b[int(len(b) * .975)],
            "se_day": day, "se_day_stock": both,
            "lower": min(b[int(len(b) * .05)], m - 1.645 * day, m - 1.796 * both)}


def matched_random(rows_by_stock, trades) -> list[float]:
    """For each trade: the same stock, hours and direction on the 10 days, within 60 judged days, without
    a rule trade whose number of true size conditions is closest. Mean gross bp."""
    rng, where = random.Random(SEED), {s: {r["date"]: i for i, r in enumerate(rows)} for s, rows in rows_by_stock.items()}
    out = []
    for t in trades:
        rows = rows_by_stock[t["symbol"]]
        i = where[t["symbol"]][t["date"]]
        near = [r for r in rows[max(0, i - 60):i + 61] if not r["side"]]
        near.sort(key=lambda r: (abs(r["count"] - t["count"]), rng.random()))
        out.append(mean([t["side"] * (r["exit"] / r["entry"] - 1) * 1e4 for r in near[:10]]))
    return out


def coin_flip(trades, draws=10000) -> float:
    """p: share of draws in which flipping all directions of a day together does at least as well."""
    day = defaultdict(float)
    for t in trades:
        day[t["date"]] += t["side"] * (t["exit"] / t["entry"] - 1)
    v, rng = list(day.values()), random.Random(SEED + 1)
    real = sum(v)
    return (1 + sum(sum(x if rng.random() < .5 else -x for x in v) >= real for _ in range(draws))) / (draws + 1)
