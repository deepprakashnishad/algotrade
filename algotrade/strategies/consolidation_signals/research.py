"""The research comparison shared by the strategies on consolidation-scanner signals: the variants of
one deployment replayed on the same data, from the replay's own trades and the opportunities the
strategy journalled; nothing is estimated. Below 30 trades a result is marked a screening sample.
Nothing here picks a variant or calls one profitable.

A strategy adds its own breakdowns with ``sections``: ``(setups, trades) -> {name: rows}``, each
written to ``research_<name>.csv`` and as a table in ``research.md``.
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from pathlib import Path
from typing import Callable

from ...journal import StrategyDB
from ...reports import MIN_SAMPLE, metrics

SAMPLES = ("ALL", "IN_SAMPLE", "OUT_OF_SAMPLE")
STOPS = ("STOP_LOSS", "BREAKEVEN_STOP", "PROFIT_LOCK_STOP", "INVALID_RISK_AT_FILL")


def load_setups(folder: Path) -> list[dict]:
    db = StrategyDB(Path(folder) / "replay.sqlite", "replay")
    try:
        rows = db.query("SELECT symbol, trading_date, outcome, reasons, details FROM setups ORDER BY setup_start, token")
    finally:
        db.close()
    return [{**json.loads(r["details"]), "symbol": r["symbol"], "trading_date": r["trading_date"],
             "outcome": r["outcome"], "reasons": json.loads(r["reasons"])} for r in rows]


def figures(setups: list[dict], trades: list[dict]) -> dict:
    """The funnel from scanner signals to trades, and the results of the trades."""
    m = metrics(trades)
    n = len(trades)
    exits = Counter(t["exit_reason"] for t in trades)
    qualified = [s for s in setups if s.get("decision")]
    activated = sum(s["outcome"] != "NOT_ELIGIBLE" for s in setups)
    slip = [(t.get("entry_slippage") or 0) + (t.get("exit_slippage") or 0) for t in trades]
    side = lambda d: metrics([t for t in trades if t["direction"] == d])
    return {
        "scanner_signals": len(setups), "activated": activated, "qualified_entries": len(qualified),
        "trades": n, "entry_conversion": n / activated if activated else None,
        "win_rate": m.get("win_rate"), "realized_rr": m.get("realized_rr"),
        "expectancy_gross_r": m.get("expectancy_gross_r"), "expectancy_net_r": m.get("expectancy_net_r"),
        "profit_factor": m.get("profit_factor"), "max_drawdown_r": m.get("max_drawdown_r"),
        "avg_mfe_r": m.get("avg_mfe_r"), "avg_mae_r": m.get("avg_mae_r"),
        "avg_holding_min": m["avg_duration_s"] / 60 if m.get("avg_duration_s") is not None else None,
        "target_hit_rate": exits["TARGET"] / n if n else None,
        "stop_hit_rate": sum(exits[k] for k in STOPS) / n if n else None,
        "other_exit_rate": (n - exits["TARGET"] - sum(exits[k] for k in STOPS)) / n if n else None,
        "net_pnl": m.get("net_pnl"), "gross_pnl": m.get("gross_pnl"), "charges": m.get("charges"),
        "slippage_per_share": sum(slip) / n if n else None,
        "long_trades": side("BUY")["trades"], "long_win_rate": side("BUY").get("win_rate"),
        "long_expectancy_net_r": side("BUY").get("expectancy_net_r"),
        "short_trades": side("SELL")["trades"], "short_win_rate": side("SELL").get("win_rate"),
        "short_expectancy_net_r": side("SELL").get("expectancy_net_r"),
        "ambiguous_trades": m.get("ambiguous_trades"), "screening_sample": n < MIN_SAMPLE}


def outcome(trades: list[dict]) -> dict:
    """The few figures of a slice of trades, for the breakdowns."""
    m = metrics(trades)
    return {"trades": len(trades), "win_rate": m.get("win_rate"), "expectancy_net_r": m.get("expectancy_net_r"),
            "profit_factor": m.get("profit_factor"), "screening_sample": len(trades) < MIN_SAMPLE}


def rejections(setups: list[dict]) -> Counter:
    """Why opportunities ended without a trade: outcome and the reason it ended on."""
    return Counter(f"{s['outcome']}: {s['reasons'][-1] if s['reasons'] else '-'}" for s in setups if s["outcome"] != "TRADED")


def report(runs: dict, folders: dict, market: dict, out: Path, klass,
           sections: Callable[[list[dict], list[dict]], dict[str, list[dict]]] | None = None) -> str:
    split = next(iter(runs.values())).in_sample_end
    split = split.isoformat() if split else None
    combination = " / ".join(f"{role} {tf}" for role, tf in market["timeframes"].items())
    table, reasons, configs, extra = [], {}, {}, {}
    for v, res in runs.items():
        params = {k: x for k, x in market["params"].items() if k not in ("profile", "timeframe")}
        for k, t in market["variants"][v]["params"].items():
            params[k] = {**(params.get(k) or {}), **t}
        p, scanner = klass.resolve(params)
        configs[v] = {"strategy": p.snapshot(), "scanner": scanner}
        setups = load_setups(folders[v])
        reasons[v] = rejections(setups)
        for sample in SAMPLES if split else ("ALL",):
            inside = (lambda r: True) if sample == "ALL" else (
                lambda r, s=sample: (r["trading_date"] < split) == (s == "IN_SAMPLE"))
            table.append({"variant": v, "sample": sample, "combination": combination,
                          **figures([s for s in setups if inside(s)], [t for t in res.trades if inside(t)])})
        for name, rows in (sections(setups, res.trades) if sections else {}).items():
            extra.setdefault(name, []).extend({"variant": v, **r} for r in rows)
    data = {"strategy": market["strategy"], "label": market["label"], "profile": market["profile"],
            "combination": combination, "days": len(next(iter(runs.values())).days), "out_of_sample_from": split,
            "variants": {v: market["variants"][v]["description"] for v in runs}, "configs": configs,
            "rejections": {v: dict(c.most_common()) for v, c in reasons.items()}}
    write_csv(out / "research_metrics.csv", table)
    write_csv(out / "research_rejections.csv", [{"variant": v, "reason": k, "count": n} for v, c in reasons.items()
                                                for k, n in c.most_common()])
    for name, rows in extra.items():
        write_csv(out / f"research_{name}.csv", rows)
    (out / f"{klass.short_name.lower()}_config.json").write_text(json.dumps(configs, indent=1, default=str), encoding="utf-8")
    (out / "research.json").write_text(json.dumps({**data, "table": table, "breakdowns": extra}, indent=1, default=str),
                                       encoding="utf-8")
    text = markdown(data, table, extra, f"{klass.short_name.lower()}_config.json")
    (out / "research.md").write_text(text, encoding="utf-8")
    return text


def write_csv(path: Path, rows: list[dict]) -> None:
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")


def cell(x, digits: int = 2, pct: bool = False) -> str:
    if x is None:
        return "–"
    if isinstance(x, bool):
        return "yes" if x else ""
    return f"{x * 100:.0f}%" if pct else f"{x:.{digits}f}" if isinstance(x, float) else str(x)


PCT = {"win_rate", "target_hit_rate", "stop_hit_rate", "entry_conversion", "rate", "boundary_hit_rate"}


def markdown(d: dict, table: list[dict], extra: dict[str, list[dict]], config_file: str) -> str:
    out = [f"# {d['strategy']}: research comparison", "",
           f"Data: **{d['label']}**. Profile {d['profile']}; candles {d['combination']}; {d['days']} trading days"
           + (f"; out of sample from {d['out_of_sample_from']}." if d["out_of_sample_from"] else "."), "",
           "Hypothetical replay results, not trading results. Below 30 trades a figure is a screening sample only. "
           "The variants were not chosen on these data; pick none of them on these figures alone, and never on the "
           "out-of-sample part.", ""]
    cols = [("trades", "Trades", 0, False), ("scanner_signals", "Signals", 0, False), ("qualified_entries", "Qualified", 0, False),
            ("entry_conversion", "Conversion", 0, True),
            ("win_rate", "Win rate", 0, True), ("realized_rr", "Realised RR", 2, False),
            ("expectancy_gross_r", "Exp. gross R", 3, False), ("expectancy_net_r", "Exp. net R", 3, False),
            ("profit_factor", "PF", 2, False), ("max_drawdown_r", "Max DD R", 1, False),
            ("target_hit_rate", "Targets", 0, True), ("stop_hit_rate", "Stops", 0, True),
            ("avg_mfe_r", "MFE R", 2, False), ("avg_mae_r", "MAE R", 2, False), ("avg_holding_min", "Hold min", 0, False),
            ("charges", "Charges ₹", 0, False), ("screening_sample", "Screening", 0, False)]
    for sample in SAMPLES:
        rows = [r for r in table if r["sample"] == sample]
        if not rows:
            continue
        out += [f"## {sample.replace('_', ' ').capitalize()}", "", "| Variant | " + " | ".join(c[1] for c in cols) + " |",
                "|---|" + "---|" * len(cols)]
        out += [f"| {r['variant']} | " + " | ".join(cell(r[k], dg, pc) for k, _, dg, pc in cols) + " |" for r in rows]
        out.append("")
    out += ["## Long and short (all days)", "", "| Variant | Long trades | Long win rate | Long net R | Short trades | Short win rate | Short net R |",
            "|---|---|---|---|---|---|---|"]
    out += [f"| {r['variant']} | {r['long_trades']} | {cell(r['long_win_rate'], pct=True)} | {cell(r['long_expectancy_net_r'], 3)} | "
            f"{r['short_trades']} | {cell(r['short_win_rate'], pct=True)} | {cell(r['short_expectancy_net_r'], 3)} |"
            for r in table if r["sample"] == "ALL"]
    for name, rows in extra.items():
        if not rows:
            continue
        keys = list(dict.fromkeys(k for r in rows for k in r))
        out += ["", f"## {name.replace('_', ' ').capitalize()} (all days)", "", "| " + " | ".join(keys) + " |",
                "|" + "---|" * len(keys)]
        out += ["| " + " | ".join(cell(r.get(k), 3 if "expectancy" in k else 2, k in PCT) for k in keys) + " |" for r in rows]
    out += ["", "## Why opportunities ended without a trade", ""]
    for v, c in d["rejections"].items():
        out.append(f"**{v}:** " + (", ".join(f"{k} ({n})" for k, n in c.items()) or "none"))
    out += ["", f"The exact strategy and scanner configuration of every variant is in `{config_file}`."]
    return "\n".join(out) + "\n"
