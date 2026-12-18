"""python research/opportunity_scanner/calibrate.py PRICES   (folder of 15-minute <SYMBOL>.csv files)

Prints the scanner's table, made on the 24 stocks of the signal study until November 2021, and
checks it on data that had no part in making it. Writes results.md next to this file.
"""

import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "research/h1_late_morning")]
from algotrade import opportunity as op  # noqa: E402
from run import CHECK, PRIMARY, SEARCHED  # noqa: E402

CUT = "2021-12-01"
mean = lambda x: sum(x) / len(x) if x else float("nan")


def table(rows):
    cells = defaultdict(list)
    for r in rows:
        cells[r.time, r.narrow, min(r.count, op.CAP)].append(r)
    return {(t, n): [(mean([r.big for r in cells[t, n, k]]), mean([r.further / r.usual for r in cells[t, n, k]]), len(cells[t, n, k]))
                     for k in range(op.CAP + 1)] for t in op.TIMES for n in (False, True)}


def difference(rows, high):
    """Share of big moves in the highest group minus the rest, with a standard error clustered by day."""
    a, b = [r for r in rows if high(r)], [r for r in rows if not high(r)]
    pa, pb = mean([r.big for r in a]), mean([r.big for r in b])
    day = defaultdict(float)
    for part, p, sign in ((a, pa, 1), (b, pb, -1)):
        for r in part:
            day[r.date] += sign * (r.big - p) / len(part)
    return pa, pb, len(a), math.sqrt(sum(x * x for x in day.values()))


def main(prices):
    index = op.load_csv(prices / "NIFTY_50.csv")
    rows = {s: [r for t in op.TIMES for r in op.observe(s, op.load_csv(prices / f"{s}.csv"), index, t) if r.further is not None]
            for s in (*SEARCHED, *PRIMARY, *CHECK) if (prices / f"{s}.csv").exists()}
    pick = lambda names, early: [r for s in names if s in rows for r in rows[s] if (r.date < CUT) == early]
    made = pick(SEARCHED, True)
    t = table(made)
    print("TABLE = {")
    for key, cells in t.items():
        print(f"    {key}: [" + ", ".join(f"({p:.3f}, {m:.2f})" for p, m, _ in cells) + "],")
    base = {at: round(mean([r.big for r in made if r.time == at]), 3) for at in op.TIMES}
    print("}\nBASE =", base)
    chance = {(k, i): c[0] for k, cells in t.items() for i, c in enumerate(cells)}
    groups = (("24 stocks, until Nov 2021 (made the table)", made), ("24 stocks, from Dec 2021", pick(SEARCHED, False)),
              ("12 other stocks, from Dec 2021", pick(PRIMARY, False)), ("12 other stocks, until Nov 2021", pick(PRIMARY, True)),
              ("18 NIFTY stocks of 2015, until Nov 2021", pick(CHECK, True)))
    out = ["# Opportunity Scanner: calibration and check", "", "Made by calibrate.py from real Kite history. A big move is at least twice "
           "the stock's usual move from that time to 15:00.", "", "## Chance of a big move by number of conditions", "",
           "Predicted from the first group, then what really happened in each. In brackets: number of readings.", ""]
    for at in op.TIMES:
        for narrow in (False, True):
            out += [f"### {at}{', last 5 days narrow' if narrow else ''}", "", "| Conditions | " + " | ".join(n for n, _ in groups) + " |",
                    "|---" * (len(groups) + 1) + "|"]
            tables = [table(g)[at, narrow] for _, g in groups]
            for i in range(op.CAP + 1):
                out.append(f"| {i}{'+' if i == op.CAP else ''} | " + " | ".join(f"{x[i][0]:.1%} ({x[i][2]})" if x[i][2] else "-" for x in tables) + " |")
            out.append("")
    out += ["## Does it separate?", "", f"{op.CAP} or more conditions and the last 5 days not narrow, against all other readings. "
            "Range: 95%, clustered by day.", "", "| Data | Time | Big moves, high group | Others | Difference | Mean predicted | Really |", "|---" * 7 + "|"]
    for name, g in groups:
        for at in op.TIMES:
            part = [r for r in g if r.time == at]
            pa, pb, n, se = difference(part, lambda r: r.count >= op.CAP and not r.narrow)
            out.append(f"| {name} | {at} | {pa:.1%} ({n}) | {pb:.1%} | {(pa - pb) * 100:+.1f} ({(pa - pb - 1.96 * se) * 100:+.1f} to {(pa - pb + 1.96 * se) * 100:+.1f}) points | "
                       f"{mean([chance[(at, r.narrow), min(r.count, op.CAP)] for r in part]):.1%} | {mean([r.big for r in part]):.1%} |")
    text = "\n".join(out) + "\n"
    (Path(__file__).resolve().parent / "results.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
