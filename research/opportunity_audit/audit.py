"""python research/opportunity_audit/audit.py PRICES FNO_PRICES     (see protocol.md)

Read-only audit of algotrade/opportunity.py. Writes results.md and results.json next to this file.
"""

import bisect
import json
import math
import random
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "research/h1_late_morning")]
from algotrade import opportunity as op  # noqa: E402
from run import PRIMARY, SEARCHED  # noqa: E402

CUT, BLOCK, DRAWS = "2021-12-01", 10, 4000
CASE = ("2026-12-01", "09:45")
TIMES = list(op.TIMES)


def mean(x):
    x = list(x)
    return sum(x) / len(x) if x else float("nan")


class R:
    """One reading: what the scanner said, what followed, and the ATR of that morning."""
    __slots__ = ("s", "d", "t", "chance", "expected", "usual", "atr", "move", "late", "count", "narrow", "big")


def readings(symbol, path, index):
    days = op.load_csv(path)
    daily, out = op._Daily(days), []
    for t, k in op.TIMES.items():
        for x in op.observe(symbol, days, index, t):
            if x.further is None:
                continue
            i = bisect.bisect_left(daily.dates, x.date)
            c, r = days[x.date], R()
            r.s, r.d, r.t, r.chance, r.expected, r.usual = symbol, x.date, t, x.chance, x.expected, x.usual
            r.atr = mean(daily.range[i - 14:i]) / daily.close[i - 1]
            r.move, r.late, r.count, r.narrow, r.big = x.further, abs(c[op.EXIT][3] / c[k + 1][0] - 1), x.count, x.narrow, x.big
            out.append(r)
    return days, out


def recheck(symbol, days, rows, rng, n=12):
    """Usual and move of some readings once more, from the raw candles and written independently."""
    worst, dates = 0.0, list(days)
    whole = [d for d in dates if all(q in days[d] for q in range(24))]
    for r in rng.sample(rows, min(n, len(rows))):
        k = {"09:45": 2, "11:15": 8, "13:15": 16}[r.t]
        size = lambda d: abs(days[d][22][3] - days[d][k][0]) / days[d][k][0]
        before = [d for d in whole if d < r.d][-20:]
        worst = max(worst, abs(size(r.d) - r.move), abs(sum(map(size, before)) / 20 - r.usual))
    return worst


# ------------------------------------------------------------------ statistics
def ranks(x):
    order, out = sorted(range(len(x)), key=x.__getitem__), [0.0] * len(x)
    i = 0
    while i < len(x):
        j = i
        while j + 1 < len(x) and x[order[j + 1]] == x[order[i]]:
            j += 1
        for q in range(i, j + 1):
            out[order[q]] = (i + j) / 2
        i = j + 1
    return out


def correlation(a, b):
    """Of two lists of ranks; 0 if one of them has no order."""
    ma, mb = mean(a), mean(b)
    va, vb = sum((x - ma) ** 2 for x in a), sum((x - mb) ** 2 for x in b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb) if va and vb else 0.0


def span(values):
    """Mean of a series over sessions, in their order, with a 95% range from a block bootstrap."""
    v = [x for x in values if x == x]
    n = len(v)
    if n < 3 * BLOCK:
        return mean(v), float("nan"), float("nan")
    ring, total = v + v[:BLOCK], [0.0]
    for x in ring:
        total.append(total[-1] + x)
    sums = [total[i + BLOCK] - total[i] for i in range(n)]
    rng, m = random.Random(17), math.ceil(n / BLOCK)
    draws = sorted(sum(rng.choices(sums, k=m)) / (m * BLOCK) for _ in range(DRAWS))
    return mean(v), draws[int(DRAWS * .025)], draws[int(DRAWS * .975)]


def constants(rows):
    """From the calibration set only: the ATR's scale, and the factor from each forecast to the median."""
    out = {}
    for t in TIMES:
        part = [r for r in rows if r.t == t]
        atr = mean(r.move / r.atr for r in part)
        out[t] = {"atr": atr, "expected_median": median(r.move / r.expected for r in part),
                  "usual_median": median(r.move / r.usual for r in part), "atr_median": median(r.move / (atr * r.atr) for r in part)}
    return out


def session(part, k, rng, draws=200):
    """Everything measured within one session and time."""
    k = k[part[0].t]
    part = sorted(part, key=lambda r: (-r.chance, -r.expected, r.s))
    move, norm = [r.move for r in part], [r.move / r.usual for r in part]
    rm, rn = ranks(move), ranks(norm)
    score = {"chance": [r.chance for r in part], "expected": [r.expected for r in part], "usual": [r.usual for r in part],
             "atr": [r.atr for r in part], "atr/usual": [r.atr / r.usual for r in part]}
    rs = {n: ranks(v) for n, v in score.items()}
    o = {"n": len(part), "abs": mean(move), "norm": mean(norm), "usual": mean(score["usual"]), "expected": mean(score["expected"]),
         "big": mean(r.big for r in part), "said": mean(score["chance"]), "reached": mean(r.move >= r.expected for r in part)}
    for n in ("chance", "atr/usual", "usual"):
        o[f"rho norm {n}"] = correlation(rs[n], rn)
    for n in ("expected", "atr", "usual", "chance"):
        o[f"rho abs {n}"] = correlation(rs[n], rm)
    o["rho chance, move/atr"] = correlation(rs["chance"], ranks([r.move / r.atr for r in part]))
    late = ranks([r.late for r in part])
    o["late expected"], o["late atr"], o["late usual"] = (correlation(rs[n], late) for n in ("expected", "atr", "usual"))
    o["late chance, move/atr"] = correlation(rs["chance"], ranks([r.late / r.atr for r in part]))
    order = {"scanner": range(len(part)), **{n: sorted(range(len(part)), key=lambda i, n=n: (-score[n][i], part[i].s)) for n in score if n != "chance"}}
    for size in (5, 10, 20):
        for n, idx in order.items():
            first = list(idx)[:size]
            o[f"top{size} norm {n}"] = mean(norm[i] for i in first) - o["norm"]
            o[f"top{size} abs {n}"] = mean(move[i] for i in first) - o["abs"]
            o[f"top{size} big {n}"] = mean(part[i].big for i in first)
    top = o["top10 norm scanner"] + o["norm"]
    o["beats random"] = mean((sum(norm[i] for i in rng.sample(range(len(part)), 10)) / 10 < top) for _ in range(draws))
    rest = list(range(10, len(part)))
    o["top10 above rest, norm"] = mean(norm[:10]) > mean(norm[i] for i in rest)
    o["top10 above rest, abs"] = mean(move[:10]) > mean(move[i] for i in rest)
    o["top10 above rest by"] = mean(move[:10]) - mean(move[i] for i in rest)
    base = op.BASE[part[0].t]
    o["brier"] = mean((r.chance - r.big) ** 2 for r in part)
    o["brier base"] = mean((base - r.big) ** 2 for r in part)
    forecast = {"expected": lambda r: r.expected, "usual": lambda r: r.usual, "atr": lambda r: k["atr"] * r.atr}
    for n, f in forecast.items():
        o[f"mae {n}"] = mean(abs(r.move - f(r)) for r in part)
        o[f"fair {n}"] = mean(abs(r.move - k[f"{n}_median"] * f(r)) for r in part)
        o[f"mse {n}"] = mean((r.move - f(r)) ** 2 for r in part)
    return o


DIFFERENCES = {  # name -> (scanner, baselines, higher is better)
    "Ranking of the normalised move": ("rho norm chance", ("rho norm atr/usual", "rho norm usual"), True),
    "Ranking of the absolute move": ("rho abs expected", ("rho abs atr", "rho abs usual"), True),
    "Like-for-like error": ("fair expected", ("fair atr", "fair usual"), False)}


class Set:
    """Sessions of one set of stocks."""

    def __init__(self, rows, k, least=25):
        self.rows, rng = rows, random.Random(5)
        groups = defaultdict(list)
        for r in rows:
            groups[r.d, r.t].append(r)
        self.by = {key: session(g, k, rng) for key, g in sorted(groups.items()) if len(g) >= least}
        self.days = sorted({d for d, _ in self.by})

    def series(self, f, days=None, at=None):
        """One value per session: the mean over the times."""
        f = f if callable(f) else (lambda o, n=f: o[n])
        out = []
        for d in days if days is not None else self.days:
            x = [f(self.by[d, t]) for t in ([at] if at else TIMES) if (d, t) in self.by]
            if x:
                out.append(mean(x))
        return out

    def span(self, f, **kw):
        return span(self.series(f, **kw))


def difference(name, base):
    a, _, up = DIFFERENCES[name]
    return (lambda o: o[a] - o[base]) if up else (lambda o: o[base] - o[a])  # positive: the scanner is better


def stronger(s, name):
    a, bases, up = DIFFERENCES[name]
    level = {b: mean(s.series(b)) for b in bases}
    return (max if up else min)(level, key=level.get)


# ---------------------------------------------------------------------- report
def main(prices, fno):
    rng = random.Random(3)
    index = op.load_csv(prices / "NIFTY_50.csv")
    calibration, studied, new, worst = [], [], [], 0.0
    for s in (*SEARCHED, *PRIMARY):
        days, rows = readings(s, prices / f"{s}.csv", index)
        worst = max(worst, recheck(s, days, rows, rng))
        studied += [r for r in rows if r.d >= CUT]
        if s in SEARCHED:
            calibration += [r for r in rows if r.d < CUT]
    for f in sorted(fno.glob("*.csv")):
        days, rows = readings(f.stem, f, index)
        if rows:
            worst = max(worst, recheck(f.stem, days, rows, rng))
        new += [r for r in rows if r.d >= CUT]
    k = constants(calibration)
    N, S = Set(new, k), Set(studied, k)
    out, data = [], {"recheck_worst": worst, "constants": k}
    add = out.append
    pp = lambda x: "-" if x != x else f"{x * 100:+.3f}"
    c3 = lambda v: f"{v[0]:+.3f} ({v[1]:+.3f} to {v[2]:+.3f})"
    p3 = lambda v: f"{v[0] * 100:+.3f} ({v[1] * 100:+.3f} to {v[2] * 100:+.3f})"

    add("# Audit of the Opportunity Scanner: results\n")
    add("Made by audit.py from real Kite history; definitions and the decision rule, fixed beforehand, are in [protocol.md](protocol.md). "
        "Moves are % of the price; ranges are 95%.\n")
    add(f"New stocks: {len({r.s for r in new})} stocks, {len(N.days)} sessions, {len(new):,} readings, {N.days[0]} to {N.days[-1]}. "
        f"Studied stocks: {len({r.s for r in studied})}, {len(studied):,} readings. Calibration: {len(calibration):,} readings.\n")
    add(f"Usual and move recalculated from raw candles for about 12 readings per stock: largest difference {worst:.1e}.\n")

    # --- the case
    add("## The session of 1 December 2026, 09:45, among all sessions at 09:45 (36 studied stocks)\n")
    o, at = S.by[CASE], [S.by[key] for key in S.by if key[1] == CASE[1]]
    place = lambda f: mean(f(x) < f(o) for x in at)
    add("| | That session | Average session | Share of sessions below it |\n|---|---|---|---|")
    for label, f, show in (
            ("Mean normalised move of all stocks", lambda x: x["norm"], lambda v: f"{v:.2f}"), ("Mean move", lambda x: x["abs"], pp), ("Mean usual move", lambda x: x["usual"], pp),
            ("Share of big moves", lambda x: x["big"], lambda v: f"{v:.1%}"), ("Share that reached the expected move", lambda x: x["reached"], lambda v: f"{v:.1%}"),
            ("First 10 minus the rest", lambda x: x["top10 above rest by"], pp), ("Error: expected minus usual", lambda x: x["mae expected"] - x["mae usual"], pp)):
        add(f"| {label} | {show(f(o))} | {show(mean(map(f, at)))} | {place(f):.0%} |")
    add(f"\nSessions at 09:45 without any big move: {mean(x['big'] == 0 for x in at):.1%}. With independent stocks and the stated chances it would be {mean((1 - x['said']) ** x['n'] for x in at):.2%}.\n")

    # --- size
    add("## Size: is the expected move right on average?\n")
    add("| Set | Time | Mean expected | Mean usual | Mean move | Move / expected | Reached expected | Median of move / expected |\n|---|---|---|---|---|---|---|---|")
    for name, rows in (("Calibration", calibration), ("New stocks", new), ("Studied stocks", studied)):
        for t in TIMES:
            p = [r for r in rows if r.t == t]
            e, u, m = mean(r.expected for r in p), mean(r.usual for r in p), mean(r.move for r in p)
            add(f"| {name} | {t} | {e:.3%} | {u:.3%} | {m:.3%} | {m / e:.3f} | {mean(r.move >= r.expected for r in p):.1%} | {median(r.move / r.expected for r in p):.2f} |")
    add("\nBy how high the usual move is compared with the stock's ATR, in fifths (new stocks, all times):\n")
    add("| Usual / ATR | Mean usual | Mean expected | Mean move | Move / expected | Big moves | Mean chance |\n|---|---|---|---|---|---|---|")
    fifths = defaultdict(list)
    for t in TIMES:
        p = sorted((r for r in new if r.t == t), key=lambda r: r.usual / r.atr)
        for i, r in enumerate(p):
            fifths[i * 5 // len(p)].append(r)
    for i, label in enumerate(("lowest", "2", "3", "4", "highest")):
        p = fifths[i]
        e, m = mean(r.expected for r in p), mean(r.move for r in p)
        add(f"| {label} | {mean(r.usual for r in p):.3%} | {e:.3%} | {m:.3%} | {m / e:.2f} | {mean(r.big for r in p):.1%} | {mean(r.chance for r in p):.1%} |")

    # --- probability
    add("\n## Probability\n")
    groups = defaultdict(list)
    for r in new:
        groups[r.t, r.narrow, min(r.count, op.CAP)].append(r)
    add("New stocks. A range clustered by session.\n\n| Time | Last 5 days | Conditions | Readings | Predicted | Observed | Difference in points |\n|---|---|---|---|---|---|---|")
    off = []
    for (t, narrow, n), p in sorted(groups.items()):
        said, saw, day = p[0].chance, mean(r.big for r in p), defaultdict(float)
        for r in p:
            day[r.d] += r.big - saw
        se = math.sqrt(sum(x * x for x in day.values())) / len(p)
        if len(p) >= 500:
            off.append(abs(saw - said))
        add(f"| {t} | {'narrow' if narrow else 'normal'} | {n}{'+' if n == op.CAP else ''} | {len(p):,} | {said:.1%} | {saw:.1%} | {(saw - said) * 100:+.1f} (± {1.96 * se * 100:.1f}) |")
    add("\n| Set | Mean predicted | Observed | Brier, scanner | Brier, base rate | Improvement | Skill |\n|---|---|---|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        b, b0 = mean(s.series("brier")), mean(s.series("brier base"))
        d = s.span(lambda o: o["brier base"] - o["brier"])
        add(f"| {name} | {mean(s.series('said')):.1%} | {mean(s.series('big')):.1%} | {b:.5f} | {b0:.5f} | {d[0]:+.5f} ({d[1]:+.5f} to {d[2]:+.5f}) | {1 - b / b0:.2%} |")

    # --- ranking
    add("\n## Ranking: Spearman correlation within a session\n")
    add("| Set | Score | With the normalised move | With the absolute move |\n|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        for label, a, b in (("Chance", "rho norm chance", "rho abs chance"), ("Expected", None, "rho abs expected"), ("ATR", None, "rho abs atr"),
                            ("Usual", "rho norm usual", "rho abs usual"), ("ATR / usual", "rho norm atr/usual", None)):
            add(f"| {name} | {label} | {c3(s.span(a)) if a else '-'} | {c3(s.span(b)) if b else '-'} |")
    add("\n## First 5, 10 and 20 stocks, minus the average stock of the session\n")
    for what, unit in (("norm", "normalised move (1 = usual)"), ("abs", "move in % of the price")):
        show = c3 if what == "norm" else p3
        add(f"In {unit}:\n\n| Set | List | Scanner | By expected | By ATR | By usual | By ATR / usual |\n|---|---|---|---|---|---|---|")
        for name, s in (("New stocks", N), ("Studied stocks", S)):
            for size in (5, 10, 20):
                add(f"| {name} | First {size} | " + " | ".join(show(s.span(f"top{size} {what} {n}")) for n in ("scanner", "expected", "atr", "usual", "atr/usual")) + " |")
        add("")
    add("Share of big moves:\n\n| Set | All | First 5 | First 10 | First 20 | First 10 by ATR / usual |\n|---|---|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        add(f"| {name} | {mean(s.series('big')):.1%} | " + " | ".join(f"{mean(s.series(f'top{z} big scanner')):.1%}" for z in (5, 10, 20)) + f" | {mean(s.series('top10 big atr/usual')):.1%} |")
    add("\nConsistency of the scanner's first 10 (share of sessions and times):\n\n| Set | More normalised move than the rest | More absolute move than the rest | Random lists of 10 it beats |\n|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        b = s.span("beats random")
        add(f"| {name} | {mean(s.series('top10 above rest, norm')):.1%} | {mean(s.series('top10 above rest, abs')):.1%} | {b[0]:.1%} ({b[1]:.1%} to {b[2]:.1%}) |")

    # --- error
    add("\n## Mean absolute error, percentage points\n")
    add("| Set | Time | Expected | Usual | ATR | Like for like: expected | usual | ATR |\n|---|---|---|---|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        for t in (None, *TIMES):
            add(f"| {name} | {t or 'all'} | " + " | ".join(f"{mean(s.series(f'{kind} {n}', at=t)) * 100:.4f}" for kind in ("mae", "fair") for n in ("expected", "usual", "atr")) + " |")
    add("\nScanner's advantage (positive: lower error):\n\n| Set | As shown, against usual | As shown, against ATR | Like for like, against usual | Like for like, against ATR |\n|---|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        add(f"| {name} | " + " | ".join(p3(s.span(lambda o, a=a, b=b: o[f"{a} {b}"] - o[f"{a} expected"])) for a in ("mae", "fair") for b in ("usual", "atr")) + " |")
    add("\nRoot mean squared error (fits a forecast of the mean):\n\n| Set | Expected | Usual | ATR |\n|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        add(f"| {name} | " + " | ".join(f"{math.sqrt(mean(s.series(f'mse {n}'))) * 100:.4f}" for n in ("expected", "usual", "atr")) + " |")

    # --- market volatility
    daily = op._Daily(index)
    level = {}
    values = [mean(daily.range[i - 14:i]) / daily.close[i - 1] if i >= 14 else None for i in range(len(daily.dates))]
    for i, d in enumerate(daily.dates):
        if i >= 264:
            level[d] = mean(x < values[i] for x in values[i - 250:i])
    before = {n: [d for d in N.days if d in level and lo <= level[d] < hi] for n, lo, hi in (("low", 0, 1 / 3), ("middle", 1 / 3, 2 / 3), ("high", 2 / 3, 1.01))}
    quiet = sorted(N.days, key=lambda d: mean(N.by[d, t]["norm"] for t in TIMES if (d, t) in N.by))
    n3 = len(quiet) // 3
    after = {"low": sorted(quiet[:n3]), "middle": sorted(quiet[n3:2 * n3]), "high": sorted(quiet[2 * n3:])}
    years = {y: [d for d in N.days if d[:4] == y] for y in sorted({d[:4] for d in N.days})}
    case = level.get(CASE[0])
    add(f"\n## Market-wide volatility and years (new stocks)\n\nNIFTY's ATR on {CASE[0]} was higher than on {case:.0%} of the 250 days before.\n")
    base = {name: stronger(N, name) for name in DIFFERENCES}
    add("Scanner's advantage over the stronger baseline: " + "; ".join(f"{n}: {b}" for n, b in base.items()) + ".\n")
    add("| Sessions | Number | Normalised move | Predicted / observed big | Reached expected | First 10 minus average, normalised | " + " | ".join(DIFFERENCES) + " |\n|" + "---|" * 9)

    def line(label, days=None, at=None):
        kw = {"days": days, "at": at}
        cells = [span(N.series(difference(n, b), **kw)) for n, b in base.items()]
        add(f"| {label} | {len(days) if days is not None else len(N.days)} | {mean(N.series('norm', **kw)):.2f} | {mean(N.series('said', **kw)):.1%} / {mean(N.series('big', **kw)):.1%} | "
            f"{mean(N.series('reached', **kw)):.1%} | {c3(N.span('top10 norm scanner', **kw))} | {c3(cells[0])} | {c3(cells[1])} | {p3(cells[2])} |")
        return [c[0] for c in cells]

    line("All")
    times = [line(f"At {t}", at=t) for t in TIMES]
    known = [line(f"NIFTY's ATR before the scan: {n}", days=d) for n, d in before.items()]
    for n, d in after.items():
        line(f"Moves of all stocks that day, known afterwards: {n}", days=d)
    yearly = [line(y, days=d) for y, d in years.items()]

    # --- diagnosis
    add("\n## Diagnosis: do the conditions add anything to the ATR?\n")
    add("| Set | Chance with move / ATR | The same, move from 15 minutes later | Late move: expected | Late move: ATR | Late move: usual |\n|---|---|---|---|---|---|")
    for name, s in (("New stocks", N), ("Studied stocks", S)):
        add(f"| {name} | " + " | ".join(c3(s.span(x)) for x in ("rho chance, move/atr", "late chance, move/atr", "late expected", "late atr", "late usual")) + " |")
    add("\nMean move / (ATR x constant) by number of conditions, new stocks, last 5 days not narrow:\n\n| Time | " + " | ".join(f"{i}{'+' if i == op.CAP else ''}" for i in range(op.CAP + 1)) + " |\n|" + "---|" * (op.CAP + 2))
    for t in TIMES:
        add(f"| {t} | " + " | ".join(f"{mean(r.move / (k[t]['atr'] * r.atr) for r in groups[t, False, i]):.2f}" for i in range(op.CAP + 1)) + " |")

    # --- decision
    brier = N.span(lambda o: o["brier base"] - o["brier"])
    against = {n: {b: N.span(difference(n, b)) for b in DIFFERENCES[n][1]} for n in DIFFERENCES}
    better = {n: all(v[1] > 0 for v in x.values()) for n, x in against.items()}
    top = N.span("top10 norm scanner")
    names = list(DIFFERENCES)
    steady = all(x > 0 for row in times + known for x in row) and all(sum(row[i] > 0 for row in yearly) >= 5 for i in range(3))
    same = all(mean(S.series(difference(n, b))) > 0 for n in DIFFERENCES for b in DIFFERENCES[n][1])
    checks = [
        ("1. Probability: Brier score better than the base rate, groups within 3 points", brier[1] > 0 and max(off) <= .03, f"improvement {brier[0]:+.5f}, lower end {brier[1]:+.5f}; largest miss {max(off) * 100:.1f} points"),
        ("2. Ranking, normalised: first 10 above average and correlation above both baselines", top[1] > 0 and better[names[0]], f"first 10 {c3(top)}; " + "; ".join(f"against {b.removeprefix('rho norm ')} {c3(v)}" for b, v in against[names[0]].items())),
        ("3. Ranking, absolute: correlation above both baselines", better[names[1]], "; ".join(f"against {b.removeprefix('rho abs ')} {c3(v)}" for b, v in against[names[1]].items())),
        ("4. Size: like-for-like error below both baselines", better[names[2]], "; ".join(f"against {b.removeprefix('fair ')} {p3(v)}" for b, v in against[names[2]].items())),
        ("5. Consistency: times, years, market volatility", steady, f"years better (of {len(yearly)}): " + ", ".join(str(sum(row[i] > 0 for row in yearly)) for i in range(3))),
        ("Same signs on the studied stocks", same, "")]
    kept = all(ok for _, ok, _ in checks)
    head = [f"## Decision: {'KEPT' if kept else 'ARCHIVED'}\n", "| Criterion | Met | Value |\n|---|---|---|"] + [f"| {n} | {'yes' if ok else '**no**'} | {v} |" for n, ok, v in checks]
    out[4:4] = ["\n".join(head) + "\n"]
    data.update(kept=kept, checks=checks)
    (HERE / "results.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    (HERE / "results.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
