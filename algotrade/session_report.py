"""Does the time of day matter? Compares market sessions for one strategy.

Two views, because they answer different questions:

- Attribution: one replay with every session allowed, its trades grouped by the session they
  were entered in.
- Independent: one more replay per session, with entries allowed only there. A position,
  a setup or a daily limit used up earlier in the day no longer gets in the way, so the trades
  can differ from the attribution's.

Same data, same parameters, same costs. Only the baseline variant (V0) counts.

Trades of one day are not independent of each other, so the intervals around an average treat
the day, not the trade, as the unit. Nothing here recommends a session.
"""

from __future__ import annotations

import csv
import io
import json
import statistics
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import NormalDist

from .market_sessions import OUTSIDE, MarketSessions
from .replay import ReplayResult
from .reports import MIN_SAMPLE, metrics

ALL = "all"
PERIODS = 4  # equal parts of the replayed days, to see whether a result holds over time
SAMPLES = ("ALL", "IN_SAMPLE", "OUT_OF_SAMPLE")


def _r(x: float | None, digits: int = 4) -> float | None:
    return None if x is None else round(x, digits)


def _interval(estimate: float, parts: list[tuple[str, float]], z: float) -> tuple[float, float] | None:
    """``parts``: each trade's day and its contribution to the error of ``estimate``."""
    by_day: dict[str, float] = defaultdict(float)
    for day, x in parts:
        by_day[day] += x
    n = len(by_day)
    if n < 2:
        return None
    half = z * (sum(x * x for x in by_day.values()) * n / (n - 1)) ** 0.5
    return estimate - half, estimate + half


def _results(rows: list[dict]) -> list[tuple[str, float]]:
    return [(r["trading_date"], r["net_r"]) for r in rows if r.get("net_r") is not None]


def expectancy_interval(rows: list[dict], z: float = NormalDist().inv_cdf(0.975)) -> tuple[float, float] | None:
    """95% interval of the average net R per trade."""
    xs = _results(rows)
    if not xs:
        return None
    mean = statistics.mean(x for _, x in xs)
    return _interval(mean, [(d, (x - mean) / len(xs)) for d, x in xs], z)


def difference(rows: list[dict], others: list[dict], looks: int) -> dict | None:
    """Average net R of ``rows`` minus that of ``others``. The interval is wider the more
    sessions are compared (``looks``): one of several always looks best by luck."""
    a, b = _results(rows), _results(others)
    if len(a) < MIN_SAMPLE or len(b) < MIN_SAMPLE:
        return None
    ma, mb = statistics.mean(x for _, x in a), statistics.mean(x for _, x in b)
    span = _interval(ma - mb, [(d, (x - ma) / len(a)) for d, x in a] + [(d, -(x - mb) / len(b)) for d, x in b],
                     NormalDist().inv_cdf(1 - 0.025 / looks))
    return None if span is None else {"value": _r(ma - mb), "low": _r(span[0]), "high": _r(span[1])}


def _stats(rows: list[dict], days: int, hours: float, counts: dict | None) -> dict:
    m = metrics(rows)
    xs = [x for _, x in _results(rows)]
    span = expectancy_interval(rows)
    sd = statistics.stdev(xs) if len(xs) > 1 else 0
    net = sum(r["net_pnl"] or 0.0 for r in rows)
    return {**m, "expectancy_low": _r(span[0]) if span else None, "expectancy_high": _r(span[1]) if span else None,
            "risk_adjusted": _r(statistics.mean(xs) / sd) if sd else None,
            "avg_trades_per_day": _r(len(rows) / days) if days else None,
            "net_per_hour": _r(net / (hours * days)) if days and hours else None,
            "signals": counts["signals"] if counts else None, "rejected": counts["rejected"] if counts else None,
            "session_blocked": counts["session_blocked"] if counts else None}


def _sum(by_session: dict[str, dict[str, int]]) -> dict[str, int]:
    return {k: sum(c[k] for c in by_session.values()) for k in ("signals", "rejected", "session_blocked")}


def _target(rows: list[dict]) -> str | None:
    """The reward-to-risk the strategy aims for, not what it got."""
    found = {r["details"].get("target_rr") for r in rows} - {None}
    if found:
        return " or ".join(f"1:{x:g}" for x in sorted(found))
    exits = {r.get("exit_mode") for r in rows}
    return "1:3 to 1:5" if exits == {"EXTEND_3R_5R"} else None


def compare(runs: dict[str, ReplayResult], sessions: MarketSessions) -> dict:
    """``runs``: ``"all"`` and one per session name."""
    base = runs[ALL]
    days, split = base.days, base.in_sample_end
    trades = {name: [r for r in res.trades if r["variant"] == "V0"] for name, res in runs.items()}
    hours = {s.name: s.hours for s in sessions.sessions}
    everything = sum(hours.values())
    n_days = {"ALL": len(days), "IN_SAMPLE": sum(split is None or d < split for d in days),
              "OUT_OF_SAMPLE": sum(split is not None and d >= split for d in days)}
    names = sessions.names
    if any(r["entry_session"] == OUTSIDE for r in trades[ALL]):
        names = [*names, OUTSIDE]

    attribution, independent = [], []
    for sample in SAMPLES if split else SAMPLES[:1]:
        def pick(rows: list[dict]) -> list[dict]:
            return rows if sample == "ALL" else [r for r in rows if r["sample"] == sample]

        def counts(c: dict | None) -> dict | None:
            return c if sample == "ALL" else None

        total = _stats(pick(trades[ALL]), n_days[sample], everything, counts(_sum(base.by_session)))
        none = {"signals": 0, "rejected": 0, "session_blocked": 0}
        attribution.append({"sample": sample, "session": ALL, **total})
        independent.append({"sample": sample, "session": ALL, **total})
        for name in names:
            mine = [r for r in pick(trades[ALL]) if r["entry_session"] == name]
            attribution.append({"sample": sample, "session": name, **_stats(
                mine, n_days[sample], hours.get(name, 0), counts(base.by_session.get(name, none)))})
        for name in sessions.names:
            independent.append({"sample": sample, "session": name, **_stats(
                pick(trades[name]), n_days[sample], hours[name], counts(_sum(runs[name].by_session)))})

    blocks = _blocks(days)
    out = {
        "sessions": [{"name": s.name, "start": f"{s.start:%H:%M}", "end": f"{s.end:%H:%M}", "hours": s.hours}
                     for s in sessions.sessions],
        "days": len(days), "target_rr": _target(trades[ALL]), "attribution": attribution, "independent": independent,
        "periods": [{"from": a.isoformat(), "to": b.isoformat(), **{
            name: _period(trades[name], a, b) for name in (ALL, *sessions.names)}} for a, b in blocks]}
    out["findings"] = [_finding(name, out, trades) for name in sessions.names]
    out["conclusion"] = _conclusion(out["findings"])
    return out


def _blocks(days: list[date]) -> list[tuple[date, date]]:
    n = min(PERIODS, len(days))
    cut = [len(days) * i // n for i in range(n + 1)] if n else []
    return [(days[a], days[b - 1]) for a, b in zip(cut, cut[1:])]


def _period(rows: list[dict], first: date, last: date) -> dict:
    xs = [x for d, x in _results(rows) if first.isoformat() <= d <= last.isoformat()]
    return {"trades": len(xs), "expectancy_net_r": _r(statistics.mean(xs)) if xs else None}


def _finding(name: str, out: dict, trades: dict[str, list[dict]]) -> dict:
    """What the numbers support for one session, each with its limits."""
    rows = {(s["sample"], s["session"]): s for s in out["independent"]}
    m, everything = rows["ALL", name], rows["ALL", ALL]
    n = m["trades"]
    enough = n >= MIN_SAMPLE
    f: dict = {"session": name, "trades": n, "enough_trades": enough}
    if not enough:
        f.update(expectancy="TOO_FEW_TRADES", excessive_losses=None, risk_adjusted_better=None, consistent=None,
                 differs_from_rest=None)
        f["notes"] = [f"{n} trades, under the {MIN_SAMPLE} needed to say anything."]
        return f
    avg, low, high = m["expectancy_net_r"], m["expectancy_low"], m["expectancy_high"]
    known = low is not None
    f["expectancy"] = "UNCLEAR" if not known or low <= 0 <= high else "POSITIVE" if low > 0 else "NEGATIVE"
    span = f"{avg:+.2f} R per trade after costs, 95% range {low:+.2f} to {high:+.2f}" if known else "no R available"
    notes = [{"POSITIVE": f"Positive: {span}.", "NEGATIVE": f"Loses money: {span}.",
              "UNCLEAR": f"Can't be told from zero: {span}."}[f["expectancy"]]]

    f["excessive_losses"] = f["expectancy"] == "NEGATIVE" or (
        m["max_drawdown_r"] > everything["max_drawdown_r"] and m["net_pnl"] < 0)
    if f["excessive_losses"] and f["expectancy"] != "NEGATIVE":
        notes.append(f"Its largest drawdown, {m['max_drawdown_r']:.1f} R, is deeper than that of all sessions "
                     f"together ({everything['max_drawdown_r']:.1f} R).")

    # From the replays of one session each: with one trade a day, the replay of all sessions
    # has few trades left in the later ones, and only on days when nothing happened earlier.
    others = [s["name"] for s in out["sessions"] if s["name"] != name]
    rest = difference(trades[name], [r for s in others for r in trades[s]], len(out["sessions"]))
    f["difference"] = rest
    f["differs_from_rest"] = None if rest is None else rest["low"] > 0 or rest["high"] < 0
    if rest:
        what = ("not measurably different from" if not f["differs_from_rest"]
                else "better than" if rest["value"] > 0 else "worse than")
        notes.append(f"Per trade it is {what} the other sessions on their own: {rest['value']:+.2f} R, range "
                     f"{rest['low']:+.2f} to {rest['high']:+.2f}.")

    samples = [s for s in SAMPLES if (s, name) in rows]
    ratios = [(rows[s, name]["risk_adjusted"], rows[s, ALL]["risk_adjusted"]) for s in samples]
    f["risk_adjusted_better"] = (all(a is not None and b is not None and a > b for a, b in ratios)
                                 and m["max_drawdown_r"] <= everything["max_drawdown_r"]
                                 and bool(f["differs_from_rest"]) and rest["value"] > 0)
    if m["risk_adjusted"] is not None and everything["risk_adjusted"] is not None:
        notes.append(f"Trading only this session {'improves' if f['risk_adjusted_better'] else 'does not reliably improve'}"
                     f" the result for the risk taken: {m['risk_adjusted']:+.3f} against {everything['risk_adjusted']:+.3f}"
                     f" (average R ÷ spread of R), drawdown {m['max_drawdown_r']:.1f} against "
                     f"{everything['max_drawdown_r']:.1f} R.")

    averages = [p[name]["expectancy_net_r"] for p in out["periods"]]
    up = sum(a is not None and a > 0 for a in averages)
    f["positive_periods"], f["periods"] = up, len(averages)
    f["consistent"] = up in (0, len(averages)) and None not in averages
    notes.append(f"Positive in {up} of {len(averages)} equal periods.")
    f["notes"] = notes
    return f


def _conclusion(findings: list[dict]) -> str:
    good = [f["session"] for f in findings if f["expectancy"] == "POSITIVE"]
    edge = [f"{f['session']} ({'better' if f['difference']['value'] > 0 else 'worse'})" for f in findings
            if f["differs_from_rest"]]
    if not any(f["enough_trades"] for f in findings):
        return "Too few trades in every session to judge."
    parts = ["Positive after costs, beyond chance: " + (", ".join(good) if good else "no session") + "."]
    parts.append("Measurably different from the other sessions, per trade: " + (", ".join(edge) if edge else "no session") + ".")
    better = [f["session"] for f in findings if f["risk_adjusted_better"]]
    parts.append(f"Restricting entries to {' or '.join(better)} improved the result for the risk taken; check it on "
                 "days not used here before relying on it." if better
                 else "Restricting entries to one session did not reliably improve the result for the risk taken.")
    return " ".join(parts)


# ---------------------------------------------------------------- files
ROWS = (  # metric, heading, how it is written
    ("signals", "Total signals", "n"), ("trades", "Total trades", "n"), ("rejected", "Rejected signals", "n"),
    ("session_blocked", "... by the session filter", "n"), ("wins", "Winning trades", "n"),
    ("losses", "Losing trades", "n"), ("win_rate", "Win rate", "%"), ("gross_pnl", "Gross P&L", "2"),
    ("charges", "Transaction costs", "2"), ("net_pnl", "Net P&L", "2"), ("avg_win_rs", "Average winning trade", "2"),
    ("avg_loss_rs", "Average losing trade", "2"), ("realized_rr", "Realised RR", "2"),
    ("expectancy_net_r", "Expectancy, net R", "3"), ("expectancy_low", "... 95% range from", "3"),
    ("expectancy_high", "... to", "3"), ("profit_factor", "Profit factor", "2"),
    ("max_drawdown_r", "Max drawdown, R", "1"), ("max_drawdown_rs", "Max drawdown, P&L", "2"),
    ("max_consecutive_losses", "Losses in a row", "n"), ("avg_duration_s", "Average duration, min", "min"),
    ("avg_trades_per_day", "Trades per day", "2"), ("net_per_hour", "Net P&L per trading hour", "2"),
    ("risk_adjusted", "Average R ÷ spread of R", "3"), ("avg_mfe_r", "Average MFE, R", "2"),
    ("avg_mae_r", "Average MAE, R", "2"))


def _cell(value, how: str) -> str:
    if value is None:
        return "–"
    if how == "n":
        return f"{value}"
    if how == "%":
        return f"{value * 100:.1f}%"
    if how == "min":
        return f"{value / 60:.0f}"
    return f"{value:,.{how}f}"


def markdown(c: dict) -> str:
    lines = ["## Market sessions", "",
             "Sessions: " + ", ".join(f"{s['name']} {s['start']}–{s['end']}" for s in c["sessions"])
             + f". {c['days']} trading days. Baseline variant only, same parameters and costs everywhere.", ""]
    if c["target_rr"]:
        lines += [f"The strategy aims for {c['target_rr']}; \"Realised RR\" is the average win ÷ average loss it got.", ""]
    for key, title, note in (
            ("independent", "Each session on its own", "One replay per column, with entries allowed only in that session."),
            ("attribution", "One replay, trades by entry session", "Every session allowed. Signals count in the session "
             "they were given in, trades in the session they were entered in.")):
        cols = [s for s in c[key] if s["sample"] == "ALL"]
        lines += [f"### {title}", "", note, "", "| Metric | " + " | ".join(s["session"].capitalize() for s in cols) + " |",
                  "|---" * (len(cols) + 1) + "|"]
        lines += [f"| {head} | " + " | ".join(_cell(s.get(k), how) for s in cols) + " |" for k, head, how in ROWS]
        small = [s["session"] for s in cols if s["sample_warning"]]
        if small:
            lines += ["", f"Under {MIN_SAMPLE} trades, too few to judge: {', '.join(small)}."]
        lines.append("")
    lines += ["### Over time", "", "Average net R per trade, each session on its own.", "",
              "| Days | All | " + " | ".join(s["name"].capitalize() for s in c["sessions"]) + " |",
              "|---" * (len(c["sessions"]) + 2) + "|"]
    names = [ALL, *(s["name"] for s in c["sessions"])]
    spans = [(f"{p['from']} to {p['to']}", p) for p in c["periods"]]
    for s in ("IN_SAMPLE", "OUT_OF_SAMPLE"):
        found = {x["session"]: x for x in c["independent"] if x["sample"] == s}
        if found:
            spans.append((s.replace("_", " ").capitalize(), found))
    lines += [f"| {label} | " + " | ".join(f"{_cell(p[n].get('expectancy_net_r'), '3')} ({p[n]['trades']})" for n in names)
              + " |" for label, p in spans]
    lines += ["", "### What this supports", ""]
    for f in c["findings"]:
        lines += [f"- **{f['session'].capitalize()}**: " + " ".join(f["notes"])]
    lines += ["", c["conclusion"], "", "These are statements about the past days replayed, not a recommendation.", ""]
    return "\n".join(lines)


def csv_text(c: dict) -> str:
    rows = [{"analysis": key, **s} for key in ("independent", "attribution") for s in c[key]]
    fields = list(dict.fromkeys(k for r in rows for k in r))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fields)
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def write(c: dict, out: Path) -> None:
    """``sessions.json`` for the dashboard, ``session_comparison.csv``, and a part of ``summary.md``."""
    (out / "sessions.json").write_text(json.dumps(c, indent=1), encoding="utf-8")
    (out / "session_comparison.csv").write_text(csv_text(c), encoding="utf-8", newline="")
    with open(out / "summary.md", "a", encoding="utf-8") as fh:
        fh.write("\n" + markdown(c))
