"""python research/h1_late_morning/run.py freeze|test PRICES   (see protocol.md)

freeze  writes the checksums of protocol, rule, runner and primary prices. Once.
test    checks them, runs the test once and writes result.json and result.md.
"""

import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rule  # noqa: E402

PRIMARY = "AXISBANK BHARTIARTL HDFCBANK ICICIBANK INFY ITC LT MARUTI RELIANCE SBIN SUNPHARMA TCS".split()
CHECK = ("ACC ADANIPORTS AMBUJACEM BAJAJ-AUTO BANKBARODA BHEL BOSCHLTD CAIRN GAIL HDFC IDEA LUPIN M&M PNB TATAMOTORS "
         "TATAPOWER TECHM VEDL YESBANK ZEEL").split()
SEARCHED = ("KOTAKBANK HINDUNILVR BAJFINANCE ASIANPAINT HCLTECH WIPRO TITAN ULTRACEMCO NTPC POWERGRID ONGC TATASTEEL "
            "JSWSTEEL HINDALCO COALINDIA BPCL GRASIM CIPLA DRREDDY HEROMOTOCO EICHERMOT INDUSINDBK BRITANNIA UPL").split()
END = "2021-12-01"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checksums(prices):
    own = {n: digest(HERE / n) for n in ("protocol.md", "rule.py", "run.py")}
    return own | {f"{s}.csv": digest(prices / f"{s}.csv") for s in ("NIFTY_50", *PRIMARY, *SEARCHED)}


def freeze(prices):
    target = HERE / "freeze.json"
    if target.exists():
        sys.exit("already frozen")
    target.write_text(json.dumps({"frozen_at": datetime.now().isoformat(timespec="seconds"), "sha256": checksums(prices)},
                                 indent=1), encoding="utf-8")
    print("frozen")


def judge(symbols, prices):
    index = rule.load(prices / "NIFTY_50.csv")
    history = rule.History(index)
    return {s: [r for r in rule.signals(s, rule.load(prices / f"{s}.csv"), index, history) if r["date"] < END]
            for s in symbols}


def column(trades, key="net", **kw):
    historical = kw.pop("historical", False)
    return [rule.net(t, t["side"], t["date"] if historical else None, **kw)[key] for t in trades]


def summary(trades, calendar, values=None):
    values = column(trades) if values is None else values
    return rule.interval(values, [t["date"] for t in trades], [t["symbol"] for t in trades], calendar) if len(trades) > 1 else None


def group(rows):
    trades = sorted((r for rs in rows.values() for r in rs if r["side"]), key=lambda r: (r["date"], r["symbol"]))
    calendar = sorted({r["date"] for rs in rows.values() for r in rs})
    gross = column(trades, "gross")
    random_ = rule.matched_random(rows, trades)
    return trades, {
        "stocks": sorted(rows), "first": calendar[0], "last": calendar[-1], "days": len(calendar),
        "judged": sum(map(len, rows.values())), "trades": len(trades), "ended_early": sum(t["short_day"] for t in trades),
        "win_rate": rule.mean([x > 0 for x in column(trades)]),
        "gross": summary(trades, calendar, gross), "net_current": summary(trades, calendar),
        "net_historical": summary(trades, calendar, column(trades, historical=True)),
        "net_stress": summary(trades, calendar, column(trades, spread="stress")),
        "net_stress_historical": summary(trades, calendar, column(trades, historical=True, spread="stress")),
        "net_2_lakh": summary(trades, calendar, column(trades, order=2e5)),
        "net_5_lakh": summary(trades, calendar, column(trades, order=5e5)),
        "costs": {"fees now": rule.mean(column(trades, "charges")), "fees then": rule.mean(column(trades, "charges", historical=True)),
                  "spread base": rule.mean(column(trades, "spread")), "spread stress": rule.mean(column(trades, "spread", spread="stress"))},
        "against_nifty": summary(trades, calendar, [g - t["side"] * t["index"] * 1e4 for g, t in zip(gross, trades)]),
        "random": rule.mean(random_), "minus_random": summary(trades, calendar, [a - b for a, b in zip(gross, random_)]),
        "coin_p": rule.coin_flip(trades),
        "slices": {name: cut(trades, calendar, key) for name, key in (
            ("stock", lambda t: t["symbol"]), ("year", lambda t: t["date"][:4]),
            ("side", lambda t: "long" if t["side"] > 0 else "short"))}}


def cut(trades, calendar, key):
    parts = defaultdict(list)
    for t in trades:
        parts[key(t)].append(t)
    return {k: {"trades": len(ts), "gross": rule.mean(column(ts, "gross")), "then": rule.mean(column(ts, historical=True)),
                "net": rule.mean(column(ts)), "win": rule.mean([x > 0 for x in column(ts)]),
                **{e: (summary(ts, calendar) or {}).get(e) for e in ("low", "high")}} for k, ts in sorted(parts.items())}


def criteria(p, check, trades):
    net = column(trades)
    stocks, years = p["slices"]["stock"], {y: v for y, v in p["slices"]["year"].items() if y != "2015"}
    total = lambda part: part["net"] * part["trades"]
    without = lambda key, parts: rule.mean([x for x, t in zip(net, trades) if key(t) != max(parts, key=lambda k: total(parts[k]))])
    best_stock = without(lambda t: t["symbol"], stocks)
    best_year = without(lambda t: t["date"][:4], p["slices"]["year"])
    good_stocks, good_years = sum(v["net"] > 0 for v in stocks.values()), sum(v["net"] > 0 for v in years.values())
    return [
        ("1. Mean after current costs at least +5 bp", p["net_current"]["mean"] >= 5, f"{p['net_current']['mean']:+.1f} bp"),
        ("2. Its lower bound above 0", p["net_current"]["lower"] > 0, f"{p['net_current']['lower']:+.1f} bp"),
        ("3. Above 0 with the stress spread", p["net_stress"]["mean"] > 0, f"{p['net_stress']['mean']:+.1f} bp"),
        ("4. Better than random entries", p["minus_random"]["lower"] > 0 and p["coin_p"] < .05,
         f"{p['minus_random']['mean']:+.1f} bp, lower bound {p['minus_random']['lower']:+.1f}; coin flip p = {p['coin_p']:.3f}"),
        ("5. Not from one stock or year", good_stocks >= 8 and good_years >= 4 and best_stock > 0 and best_year > 0,
         f"{good_stocks} of {len(stocks)} stocks and {good_years} of {len(years)} years positive; without the best stock "
         f"{best_stock:+.1f}, without the best year {best_year:+.1f} bp"),
        ("6. At least 300 trades", len(trades) >= 300, str(len(trades))),
        ("7. Positive on the survivorship group", check["net_current"]["mean"] > 0, f"{check['net_current']['mean']:+.1f} bp")]


def test(prices):
    if (HERE / "result.json").exists():
        sys.exit("the test has been run; it is not repeated")
    frozen = json.loads((HERE / "freeze.json").read_text(encoding="utf-8"))
    now = checksums(prices)
    changed = [k for k in now if now[k] != frozen["sha256"].get(k)]
    if changed:
        sys.exit(f"changed since the freeze: {changed}")
    available = [s for s in CHECK if (prices / f"{s}.csv").exists()]
    trades, primary = group(judge(PRIMARY, prices))
    _, check = group(judge(available, prices))
    busy = {r["date"] for rs in judge(SEARCHED, prices).values() for r in rs if r["side"]}
    alone = [t for t in trades if t["date"] not in busy]
    calendar = sorted({t["date"] for t in trades})
    verdicts = criteria(primary, check, trades)
    result = {"run_at": datetime.now().isoformat(timespec="seconds"), "frozen_at": frozen["frozen_at"],
              "passed": all(ok for _, ok, _ in verdicts), "criteria": verdicts, "primary": primary, "survivorship": check,
              "survivorship_missing": [s for s in CHECK if s not in available],
              "days_without_signal_in_searched_stocks": {
                  "trades": len(alone), "gross": summary(alone, calendar, column(alone, "gross")), "net": summary(alone, calendar)}}
    (HERE / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    (HERE / "result.md").write_text(text(result), encoding="utf-8")
    print(text(result))


def text(r):
    span = lambda x: "too few trades" if not x else f"{x['mean']:+.1f} ({x['low']:+.1f} to {x['high']:+.1f})"
    p, s = r["primary"], r["survivorship"]
    out = ["# H1, late-morning continuation: result", "",
           f"**{'PASSED: a promising hypothesis, not a validated strategy' if r['passed'] else 'FAILED: archived'}.** "
           f"Frozen {r['frozen_at']}, run once {r['run_at']}. Definitions: [protocol.md](protocol.md). Made by run.py. "
           "Figures are bp per trade, 0.01% of the price, with 95% ranges.", "", "## Criteria", "",
           "| Criterion | Met | Value |", "|---|---|---|"]
    out += [f"| {n} | {'yes' if ok else '**no**'} | {v} |" for n, ok, v in r["criteria"]]
    out += ["", "## Results", "", f"| | 12 stocks | Survivorship group, {len(s['stocks'])} stocks |", "|---|---|---|",
            f"| Period | {p['first']} to {p['last']} | {s['first']} to {s['last']} |",
            f"| Trades, of days judged | {p['trades']} of {p['judged']} | {s['trades']} of {s['judged']} |",
            f"| Days that ended early | {p['ended_early']} | {s['ended_early']} |",
            f"| Win rate after current costs | {p['win_rate']:.0%} | {s['win_rate']:.0%} |"]
    for label, key in (("Before costs", "gross"), ("After costs of the time", "net_historical"),
                       ("**After current costs**", "net_current"), ("... stress spread, current fees", "net_stress"),
                       ("... stress spread, fees of the time", "net_stress_historical"),
                       ("... Rs 2 lakh per trade", "net_2_lakh"), ("... Rs 5 lakh per trade", "net_5_lakh"),
                       ("Before costs, against NIFTY", "against_nifty"), ("Before costs, minus random entries", "minus_random")):
        out.append(f"| {label} | {span(p[key])} | {span(s[key])} |")
    out += [f"| Random entries, before costs | {p['random']:+.1f} | {s['random']:+.1f} |",
            f"| Coin flip p | {p['coin_p']:.3f} | {s['coin_p']:.3f} |"]
    out += [f"| Costs: {k} | {p['costs'][k]:.1f} | {s['costs'][k]:.1f} |" for k in p["costs"]]
    a = r["days_without_signal_in_searched_stocks"]
    out += ["", f"On days when none of the 24 searched stocks gave a signal: {a['trades']} trades, before costs {span(a['gross'])}, "
                f"after current costs {span(a['net'])}.",
            f"No price history at Kite: {', '.join(r['survivorship_missing']) or 'none missing'}."]
    for title, g in (("12 stocks", p), ("Survivorship group", s)):
        for name in ("stock", "year", "side"):
            out += ["", f"## {title}, by {name}", "", f"| {name.capitalize()} | Trades | Win rate | Before costs | After costs of the time | "
                    "After current costs |", "|---|---|---|---|---|---|"]
            for k, v in g["slices"][name].items():
                ends = "" if v["low"] is None else f" ({v['low']:+.1f} to {v['high']:+.1f})"
                out.append(f"| {k} | {v['trades']} | {v['win']:.0%} | {v['gross']:+.1f} | {v['then']:+.1f} | {v['net']:+.1f}{ends} |")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    {"freeze": freeze, "test": test}[sys.argv[1]](Path(sys.argv[2]))
