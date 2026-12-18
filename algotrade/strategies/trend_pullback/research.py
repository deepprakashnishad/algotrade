"""Compares the variants of trend-pullback-v1 replayed on the same data, and measures the
market conditions by session on every candle, not only where a trade happened.

Statistics are those of ``session_report``: 95% ranges that treat a day as one observation,
widened when several things are compared, and no statement from fewer than 30 cases. Nothing
here picks a variant or recommends one.
"""

from __future__ import annotations

import csv
import io
import json
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from ...journal import StrategyDB
from ...market_sessions import OUTSIDE
from ...marketdata.candles import candle_end, resample
from ...reports import MIN_SAMPLE, metrics
from ...session_report import difference, expectancy_interval
from . import rules
from .params import ADX_MODES, TrendPullbackParams
from .rules import Frame

ALL = "all"
FOLDS = 5
AHEAD = 4  # middle-timeframe candles over which a trend has to go on: about one trend candle
COLUMNS = (
    ("candidates", "Candidate setups", 0), ("rejected", "Rejected or invalidated", 0), ("missed", "Missed entries", 0),
    ("trades", "Executed trades", 0), ("fill_rate", "Entry fill rate", "%"), ("win_rate", "Win rate", "%"),
    ("avg_win_r", "Average win, R", 2), ("avg_loss_r", "Average loss, R", 2), ("realized_rr", "Realised RR", 2),
    ("expectancy_net_r", "Expectancy, net R", 3), ("low", "... 95% range from", 3), ("high", "... to", 3),
    ("expectancy_gross_r", "Expectancy before costs, R", 3), ("profit_factor", "Profit factor", 2),
    ("net_pnl", "Net P&L", 2), ("charges", "Costs", 2), ("max_drawdown_r", "Max drawdown, R", 1),
    ("max_consecutive_losses", "Losses in a row", 0), ("avg_duration_min", "Average duration, min", 0),
    ("trades_per_day", "Trades per day", 2), ("avg_mfe_r", "Average MFE, R", 2), ("avg_mae_r", "Average MAE, R", 2))


# ------------------------------------------------------------------- loading
def load_setups(folder: Path) -> list[dict]:
    db = StrategyDB(Path(folder) / "replay.sqlite", "replay")
    try:
        rows = db.query("SELECT symbol, trading_date, outcome, reasons, details FROM setups ORDER BY setup_start, token")
    finally:
        db.close()
    out = []
    for r in rows:
        d = json.loads(r["details"])
        out.append({**d, "symbol": r["symbol"], "trading_date": r["trading_date"], "outcome": r["outcome"],
                    "reasons": json.loads(r["reasons"]), "session": d["confirmation_session"] or d["created_session"]})
    return out


def _setup_id(trade: dict) -> str:
    return trade["details"]["signal"]["setup"]


# ------------------------------------------------------------------- figures
def figures(setups: list[dict], trades: list[dict], days: int) -> dict:
    """Candidates, rejections and results. Missed entries are counted, never valued."""
    n = Counter(s["outcome"] for s in setups)
    ordered = sum(bool(s["order_sessions"]) and not any(x.startswith("ORDER_REFUSED") for x in s["reasons"]) for s in setups)
    m = metrics(trades)
    span = expectancy_interval(trades)
    return {"candidates": len(setups), "rejected": n["REJECTED"] + n["INVALIDATED"], "missed": n["MISSED"],
            "orders": ordered, "fill_rate": len(trades) / ordered if ordered else None, **m,
            "low": span[0] if span else None, "high": span[1] if span else None,
            "avg_duration_min": m["avg_duration_s"] / 60 if m.get("avg_duration_s") is not None else None,
            "trades_per_day": len(trades) / days if days else None}


def funnel(setups: list[dict], p: TrendPullbackParams) -> list[dict]:
    """How many setups are left after each step. Only the filters that are switched on."""
    left = list(setups)
    steps = [("Impulse in the trend direction", lambda s: True),
             ("Pullback qualified", lambda s: s["stage"] != "IMPULSE"),
             ("Structure confirmed", lambda s: s["confirmed"] is not None)]
    if p.market_regime.enabled:
        steps.append(("Market regime passed", lambda s: s["checks"]["regime"]))
    if p.momentum.enabled:
        steps.append(("Momentum confirmed", lambda s: s["checks"]["momentum"]))
    if p.confirmation.adx_mode != "NONE":
        steps.append((f"ADX confirmed ({p.confirmation.adx_mode})", lambda s: s["checks"]["adx"][p.confirmation.adx_mode]))
    if p.risk.stop_distance_filter:
        steps.append(("Stop distance accepted", lambda s: s["checks"]["stop_distance"]))
    steps += [("Order sent in entry hours", lambda s: bool(s["order_sessions"]) and s["outcome"] != "REJECTED"),
              ("Entry filled", lambda s: s["outcome"] == "TRADED"),
              ("Position completed", lambda s: bool(s["trade"]))]
    out = []
    for name, passes in steps:
        before = len(left)
        left = [s for s in left if passes(s)]
        out.append({"step": name, "left": len(left), "pass_rate": len(left) / before if before else None})
    return out


def filter_rates(confirmed: list[dict]) -> list[dict]:
    """Each filter asked on its own, about the same confirmed setups."""
    asked = [("Market regime", lambda c: c["regime"]), ("Momentum", lambda c: c["momentum"]),
             *((f"ADX {m}", lambda c, m=m: c["adx"][m]) for m in ADX_MODES[1:]),
             ("Stop distance", lambda c: c["stop_distance"])]
    n = len(confirmed)
    return [{"filter": name, "asked": n, "rejected": n - (k := sum(bool(f(s["checks"])) for s in confirmed)),
             "pass_rate": k / n if n else None} for name, f in asked]


# ------------------------------------------------------------- market conditions
def observe(market: dict) -> list[dict]:
    """One row per completed middle-timeframe candle in market hours: the higher-timeframe
    regime then, and how far price went on in the direction of DI over the next candles of the
    same day, in ATR. The future is used only to judge, never to classify."""
    p = TrendPullbackParams.parse(market["params"])
    tfs = {r: tf.minutes for r, tf in market["timeframes"].items()}
    sessions, same_day = market["sessions"], market["profile"] in ("scalping", "intraday")
    out = []
    for symbol, bars in market["bars"].items():
        candles = {r: market["native"].get(symbol, {}).get(m) or [c for c in resample(bars, m) if c.complete]
                   for r, m in tfs.items()}
        frames = {r: Frame(p, 7 * p.indicators.adx) for r in tfs}
        queues = {r: iter(cs) for r, cs in candles.items()}
        pending = {r: next(q, None) for r, q in queues.items()}
        middle = candles["PULLBACK"]
        for i, c in enumerate(middle):
            now = candle_end(c)
            for r, f in frames.items():
                while pending[r] is not None and candle_end(pending[r]) <= now:
                    f.update(pending[r])
                    pending[r] = next(queues[r], None)
            if market["trade_from"] and c.start.date() < market["trade_from"]:
                continue
            session = sessions.name_at(now if same_day else c.start)
            if session == OUTSIDE:
                continue
            fs = {r: rules.features(f, p) for r, f in frames.items()}
            t = fs["TREND"]
            state = rules.regime(t, p)
            sign = 0 if not t or t["pdi"] is None else 1 if t["pdi"] > t["mdi"] else -1
            later = middle[i + AHEAD] if i + AHEAD < len(middle) else None
            if later is not None and same_day and later.start.date() != c.start.date():
                later = None
            atr = fs["PULLBACK"].get("atr")
            modes = rules.adx_modes(fs, sign) if sign else None
            out.append({
                "symbol": symbol, "trading_date": c.start.date().isoformat(), "session": session, "regime": state,
                "adx": t.get("adx"), "adx_rising": None if t.get("adx_slope") is None else t["adx_slope"] > 0,
                "crossovers": t.get("di_crossovers"), "all_rising": modes and modes["ALL_THREE"],
                "all_aligned": modes and modes["ALL_THREE_ALIGNED"],
                "net_r": (later.close - c.close) * sign / atr if later is not None and sign and atr else None})
    return out


def regimes_by_session(obs: list[dict], names: list[str]) -> list[dict]:
    out = []
    for name in (ALL, *names):
        rows = [o for o in obs if name in (ALL, o["session"]) and o["regime"] != rules.NO_DATA]
        n, count = len(rows), Counter(o["regime"] for o in rows)
        out.append({"session": name, "candles": n, "days": len({o["trading_date"] for o in rows}),
                    **{r: count[r] / n if n else None for r in rules.REGIMES[:4]},
                    "adx_rising": sum(bool(o["adx_rising"]) for o in rows) / n if n else None,
                    "median_adx": statistics.median(o["adx"] for o in rows) if n else None,
                    "median_crossovers": statistics.median(o["crossovers"] for o in rows) if n else None})
    return out


# ----------------------------------------------------------------- comparisons
def contrast(rows: list[dict], test, looks: int = 1) -> dict:
    """Average net R where ``test`` holds against where it doesn't."""
    yes, no = [r for r in rows if test(r) is True], [r for r in rows if test(r) is False]

    def mean(rs):
        xs = [r["net_r"] for r in rs if r["net_r"] is not None]
        return statistics.mean(xs) if xs else None

    return {"yes": len(yes), "no": len(no), "yes_avg": mean(yes), "no_avg": mean(no), "diff": difference(yes, no, looks)}


def verdict(c: dict) -> str:
    """Plain words for a contrast."""
    if c["diff"] is None:
        return f"too few cases to say ({c['yes']} against {c['no']}; {MIN_SAMPLE} needed on both sides)"
    d = c["diff"]
    what = "higher" if d["low"] > 0 else "lower" if d["high"] < 0 else "no measurable difference"
    return (f"{what}: {c['yes_avg']:+.3f} ({c['yes']}) against {c['no_avg']:+.3f} ({c['no']}), difference "
            f"{d['value']:+.3f}, 95% range {d['low']:+.3f} to {d['high']:+.3f}")


def signal_part(trade: dict, role: str, key: str):
    return trade["details"]["signal"]["features"][role].get(key)


def entry_comparison(breakout: tuple[list, list], retest: tuple[list, list]) -> dict:
    """The same confirmed setups entered at the breakout, or only if price came back."""
    (b_setups, b_trades), (r_setups, r_trades) = breakout, retest
    by_id = {_setup_id(t): t for t in b_trades}
    filled = {_setup_id(t) for t in r_trades}
    missed = {s["id"] for s in r_setups if s["outcome"] == "MISSED"}
    orders = [s for s in r_setups if s["order_sessions"] and s["outcome"] != "REJECTED"]
    m = [s["missed"] for s in r_setups if s["outcome"] == "MISSED" and s["missed"]]
    total = lambda ts: sum(t["net_r"] or 0 for t in ts)
    shared = [t for i, t in by_id.items() if i in filled | missed]
    return {
        "orders": len(orders), "filled": len(r_trades), "missed": len(missed),
        "touched_not_filled": sum(x["touched_in_time"] for x in m), "touched_later": sum(x["touched_later"] for x in m),
        "target_without_entry": sum(x["target_without_entry"] for x in m),
        "stop_breached": sum(x["stop_breached"] for x in m),
        "breakout_per_order": total(b_trades) / len(b_trades) if b_trades else None,
        "retest_per_order": total(r_trades) / len(orders) if orders else None,
        # What the breakout entry made on the setups the retest got, and on those it missed.
        "selection": contrast(shared, lambda t: _setup_id(t) in filled),
        "entry_type": {"diff": difference(r_trades, b_trades, 1), "yes": len(r_trades), "no": len(b_trades),
                       "yes_avg": _avg(r_trades), "no_avg": _avg(b_trades)}}


def _avg(rows: list[dict]) -> float | None:
    xs = [r["net_r"] for r in rows if r["net_r"] is not None]
    return statistics.mean(xs) if xs else None


def walk_forward(trades: dict[str, list[dict]], days: list[date]) -> dict:
    """In each period, the variant that had been best until then, by average net R with at
    least 30 trades. Says what choosing from a table like this one would have earned."""
    n = min(FOLDS, len(days))
    cuts = [days[len(days) * i // n].isoformat() for i in range(n)] + ["9999"] if n else []
    folds, kept = [], []
    for a, b in zip(cuts[1:], cuts[2:]):
        past = {v: [t for t in ts if t["trading_date"] < a] for v, ts in trades.items()}
        able = {v: _avg(ts) for v, ts in past.items() if len(ts) >= MIN_SAMPLE and _avg(ts) is not None}
        best = max(able, key=able.get, default=None)
        then = [t for t in trades[best] if a <= t["trading_date"] < b] if best else []
        kept += then
        folds.append({"from": a, "to": None if b == "9999" else b, "chosen": best, "before": able.get(best),
                      "trades": len(then), "after": _avg(then)})
    return {"folds": folds, "trades": len(kept), "average": _avg(kept), "range": expectancy_interval(kept)}


# ---------------------------------------------------------------------- report
def report(runs: dict, folders: dict, market: dict, out: Path) -> str:
    sessions = market["sessions"].names
    parsed = {v: TrendPullbackParams.parse({k: {**(market["params"].get(k) or {}), **t} if isinstance(t, dict) else t
                                            for k, t in {**{k: x for k, x in market["params"].items()
                                                            if k not in ("profile", "timeframe")},
                                                         **market["variants"][v]["params"]}.items()}) for v in runs}
    setups = {v: load_setups(folders[v]) for v in runs}
    trades = {v: res.trades for v, res in runs.items()}
    any_run = next(iter(runs.values()))
    days, split = any_run.days, any_run.in_sample_end
    split = split.isoformat() if split else None

    table = []
    for v in runs:
        for sample in ("ALL", "IN_SAMPLE", "OUT_OF_SAMPLE") if split else ("ALL",):
            inside = (lambda r: True) if sample == "ALL" else (
                lambda r, s=sample: (r["trading_date"] < split) == (s == "IN_SAMPLE"))
            ss, ts = [x for x in setups[v] if inside(x)], [x for x in trades[v] if inside(x)]
            n = sum(sample == "ALL" or (d.isoformat() < split) == (sample == "IN_SAMPLE") for d in days)
            for symbol in (ALL, *sorted(market["bars"])):
                for session in (ALL, *sessions):
                    table.append({"variant": v, "sample": sample, "symbol": symbol, "session": session,
                                  "timeframes": "/".join(str(tf) for tf in market["timeframes"].values()), **figures(
                                      [x for x in ss if symbol in (ALL, x["symbol"]) and session in (ALL, x["session"])],
                                      [x for x in ts if symbol in (ALL, x["symbol"]) and session in (ALL, x["entry_session"])], n)})
    funnels = {v: funnel(setups[v], parsed[v]) for v in runs}
    obs = observe(market)
    regimes = regimes_by_session(obs, sessions)
    base = "V1" if "V1" in runs else next(iter(runs))
    confirmed = [s for s in setups[base] if s["confirmed"]]
    data = {
        "strategy": market["strategy"], "label": market["label"], "days": len(days), "out_of_sample_from": split,
        "variants": {v: market["variants"][v]["description"] for v in runs}, "funnels": funnels,
        "filters": filter_rates(confirmed), "filters_asked_on": base, "regimes": regimes,
        "adx": _adx(trades, base), "questions": _questions(trades, setups, obs, base, sessions),
        "entries": {f"{a} against {b}": entry_comparison((setups[a], trades[a]), (setups[b], trades[b]))
                    for a, b in (("V1", "F-retest"), ("V4", "V5")) if a in runs and b in runs},
        "walk_forward": walk_forward(trades, days)}
    _csv(out / "research_metrics.csv", table)
    _csv(out / "research_funnel.csv", [{"variant": v, **row} for v, rows in funnels.items() for row in rows])
    _csv(out / "regime_by_session.csv", regimes)
    (out / "research.json").write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    text = markdown(data, table, market)
    (out / "research.md").write_text(text, encoding="utf-8")
    return text


def _adx(trades: dict[str, list[dict]], base: str) -> dict:
    """On the trades of the baseline, which no filter has touched."""
    rows = trades[base]
    mode = lambda m: lambda t: bool(t["details"]["signal"]["checks"]["adx"][m])
    return {m: contrast(rows, mode(m), len(ADX_MODES) - 1) for m in ADX_MODES[1:]}


def _questions(trades, setups, obs, base, sessions) -> list[dict]:
    rows, out = trades[base], []

    def ask(question: str, answer: str) -> None:
        out.append({"question": question, "answer": answer})

    weak = lambda o: o["regime"] in (rules.RANGE, rules.TRANSITION)
    if "mid" in sessions:
        seen = [{"trading_date": o["trading_date"], "session": o["session"], "net_r": float(weak(o))}
                for o in obs if o["regime"] != rules.NO_DATA]
        ask("Does the mid-session have more weak or sideways conditions? (share of candles without a trending regime)",
            verdict(contrast(seen, lambda o: o["session"] == "mid")))
    slope = lambda t: signal_part(t, "TREND", "adx_slope")
    ask("Is a falling higher-timeframe ADX associated with losing trades? (net R per trade, falling against rising)",
        verdict(contrast(rows, lambda t: None if slope(t) is None else slope(t) <= 0)))
    ask("Does a trend go on less after a falling ADX? (every candle; move in DI direction in ATR, falling against rising)",
        verdict(contrast(obs, lambda o: None if o["adx_rising"] is None else not o["adx_rising"])))
    ask("Do more than two DI crossovers make continuation less likely? (every candle)",
        verdict(contrast(obs, lambda o: None if o["crossovers"] is None else o["crossovers"] > 2)))
    ask("... and in trades? (net R, more than two crossovers against fewer)",
        verdict(contrast(rows, lambda t: None if signal_part(t, "TREND", "di_crossovers") is None
                         else signal_part(t, "TREND", "di_crossovers") > 2)))
    ask("Does a trend go on more when ADX rises on all three timeframes? (every candle)",
        verdict(contrast(obs, lambda o: o["all_rising"])))
    ask("... and with DI aligned on all three? (every candle)", verdict(contrast(obs, lambda o: o["all_aligned"])))
    good = lambda t: bool(t["details"]["signal"]["checks"]["regime"])
    if "mid" in sessions:
        mid = [t for t in rows if t["entry_session"] == "mid"]
        ask(f"Does the regime filter reduce mid-session losses? ({base} trades entered in mid, filter passed against not)",
            verdict(contrast(mid, good)))
        ask("Are setups in a valid trend profitable in the mid-session?", _level([t for t in mid if good(t)]))
        passed = [t for t in rows if good(t)]
        ask("Is it necessary to leave out the mid-session once the regime filter is on? (mid against other sessions)",
            verdict(contrast(passed, lambda t: t["entry_session"] == "mid")))
    return out


def _level(rows: list[dict]) -> str:
    if len(rows) < MIN_SAMPLE:
        return f"too few trades to say ({len(rows)}; {MIN_SAMPLE} needed)"
    low, high = expectancy_interval(rows)
    what = "yes" if low > 0 else "no, they lose" if high < 0 else "can't be told from zero"
    return f"{what}: {_avg(rows):+.3f} R per trade after costs ({len(rows)}), 95% range {low:+.3f} to {high:+.3f}"


def _csv(path: Path, rows: list[dict]) -> None:
    fields = list(dict.fromkeys(k for r in rows for k in r))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fields)
    w.writeheader()
    w.writerows({k: round(v, 4) if isinstance(v, float) else v for k, v in r.items()} for r in rows)
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")


def _cell(x, how) -> str:
    if x is None:
        return "–"
    return f"{x:.0%}" if how == "%" else f"{x:,.{how}f}"


def markdown(d: dict, table: list[dict], market: dict) -> str:
    at = {(r["variant"], r["sample"], r["symbol"], r["session"]): r for r in table}
    names = list(d["variants"])
    sessions = market["sessions"].names

    def grid(head: list[str], rows: list[list[str]]) -> list[str]:
        return ["| " + " | ".join(head) + " |", "|---" * len(head) + "|",
                *("| " + " | ".join(r) + " |" for r in rows), ""]

    def exp(r: dict) -> str:
        return f"{_cell(r.get('expectancy_net_r'), 3)} ({r['trades']})"

    data = {"REAL": "Kite history", "SYNTHETIC": "**synthetic data: says nothing about real markets**"}.get(
        d["label"], "data of unchecked origin")
    lines = [f"# {d['strategy']}: variants", "",
             f"{', '.join(sorted(market['bars']))}, {market['profile']} "
             f"({'/'.join(str(tf) for tf in market['timeframes'].values())}), {d['days']} trading days, {data}. "
             f"Same data, size and costs for every variant. Account limits are not applied. "
             f"Averages from fewer than {MIN_SAMPLE} trades mean nothing.", ""]
    lines += grid(["Variant", "What it is"], [[v, t] for v, t in d["variants"].items()])
    lines += ["## Results", ""]
    for i in range(0, len(names), 6):
        part = names[i:i + 6]
        lines += grid(["Metric", *part], [[head, *(_cell(at[v, "ALL", ALL, ALL].get(key), how) for v in part)]
                                          for key, head, how in COLUMNS])
    if d["out_of_sample_from"]:
        lines += [f"## In and out of sample (from {d['out_of_sample_from']})", "", "Net R per trade, with the number of trades.", ""]
        lines += grid(["Variant", "All days", "In sample", "Out of sample"],
                      [[v, *(exp(at[v, s, ALL, ALL]) for s in ("ALL", "IN_SAMPLE", "OUT_OF_SAMPLE"))] for v in names])
    lines += ["## By instrument and session", "", "Net R per trade, with the number of trades. Session of the entry.", ""]
    symbols = sorted(market["bars"])
    lines += grid(["Variant", *symbols, *(s.capitalize() for s in sessions)],
                  [[v, *(exp(at[v, "ALL", s, ALL]) for s in symbols), *(exp(at[v, "ALL", ALL, s]) for s in sessions)]
                   for v in names])
    lines += ["## Funnel", "", "Setups left after each step, and the share that passed it.", ""]
    for v in [x for x in ("V1", "V6") if x in names] or names[:1]:
        lines += grid([v, "Left", "Passed"], [[r["step"], _cell(r["left"], 0), _cell(r["pass_rate"], "%")] for r in d["funnels"][v]])
    lines += [f"Each filter alone, asked about the same {d['filters'][0]['asked']} confirmed setups of {d['filters_asked_on']}:", ""]
    lines += grid(["Filter", "Rejected", "Passed"],
                  [[r["filter"], _cell(r["rejected"], 0), _cell(r["pass_rate"], "%")] for r in d["filters"]])
    lines += ["## ADX confirmation", "",
              f"Trades of {d['filters_asked_on']}, where no filter is on: net R where the mode was satisfied against where it wasn't.", ""]
    lines += [f"- **{m}**: {verdict(c)}" for m, c in d["adx"].items()] + [""]
    for title, e in d["entries"].items():
        lines += [f"## Breakout or retest entry ({title})", "",
                  f"- {e['orders']} limit orders, {e['filled']} filled, {e['missed']} missed.",
                  f"- Of the missed: {e['touched_not_filled']} touched the limit in time without trading through it, "
                  f"{e['touched_later']} came back later, {e['target_without_entry']} reached the 3R target without an entry, "
                  f"{e['stop_breached']} broke the stop level.",
                  f"- Net R per trade, retest against breakout: {verdict(e['entry_type'])}",
                  f"- Net R per confirmed setup, a missed one counting 0: retest {_cell(e['retest_per_order'], 3)}, "
                  f"breakout {_cell(e['breakout_per_order'], 3)}.",
                  f"- Adverse selection, breakout result of setups the retest got against those it missed: {verdict(e['selection'])}", ""]
    lines += ["## Market conditions by session", "",
              f"Higher-timeframe regime at every completed {market['timeframes']['PULLBACK']} candle, traded or not.", ""]
    lines += grid(["Session", "Candles", "Bullish", "Bearish", "Range-bound", "Transitioning", "ADX rising", "Median ADX"],
                  [[r["session"].capitalize(), _cell(r["candles"], 0), *(_cell(r[k], "%") for k in rules.REGIMES[:4]),
                    _cell(r["adx_rising"], "%"), _cell(r["median_adx"], 1)] for r in d["regimes"]])
    lines += ["## Questions", ""] + [f"- **{q['question']}** {q['answer']}" for q in d["questions"]]
    wf = d["walk_forward"]
    lines += ["", "## Walk-forward", "", "In each period, the variant that had the best average until then.", ""]
    lines += grid(["From", "Chosen", "Average before", "Average after", "Trades"],
                  [[f["from"], f["chosen"] or "none had 30 trades", _cell(f["before"], 3), _cell(f["after"], 3), str(f["trades"])]
                   for f in wf["folds"]])
    if wf["range"]:
        lines += [f"Together: {wf['average']:+.3f} R per trade over {wf['trades']} trades, 95% range "
                  f"{wf['range'][0]:+.3f} to {wf['range'][1]:+.3f}.", ""]
    lines += ["These are statements about the past days replayed, not a recommendation.", ""]
    return "\n".join(lines)
