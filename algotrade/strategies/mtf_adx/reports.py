"""Performance metrics and CSV/Markdown reports from the trade journal.

Definitions (applied everywhere: dashboard, CSV, summary):
- Win: realized NET P&L > 0. Loss: net < 0. Breakeven: net == 0 (to the paisa).
- Gross win rate (gross P&L > 0) is reported separately.
- R: realized R = net P&L / (initial risk x qty) (net R) or price move / initial
  risk (gross R). Initial risk comes from the ACTUAL fill price.
- Realized risk-reward = average winning net R / |average losing net R|. This is
  NOT the theoretical target R:R (3R-5R); never confuse the two.
- Profit factor = sum of net profits / |sum of net losses|.
- Expectancy = average net R per trade (and in rupees).
- Max drawdown = largest peak-to-trough fall of cumulative net R (and rupees).
Small samples are flagged: nothing here labels a variant profitable or better.
"""

from __future__ import annotations

import csv
import io
import json
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path

MIN_SAMPLE = 30  # below this, results are an early screening sample only


def _f(x):
    return None if x is None else round(x, 4)


def metrics(rows: list[dict]) -> dict:
    n = len(rows)
    out: dict = {"trades": n, "sample_warning": n < MIN_SAMPLE}
    if n == 0:
        return out
    net = [r["net_pnl"] or 0.0 for r in rows]
    gross = [r["gross_pnl"] or 0.0 for r in rows]
    nr = [r["net_r"] for r in rows if r.get("net_r") is not None]
    gr = [r["gross_r"] for r in rows if r.get("gross_r") is not None]
    wins = [r for r in rows if round(r["net_pnl"] or 0, 2) > 0]
    losses = [r for r in rows if round(r["net_pnl"] or 0, 2) < 0]
    be = n - len(wins) - len(losses)
    win_r = [r["net_r"] for r in wins if r.get("net_r") is not None]
    loss_r = [r["net_r"] for r in losses if r.get("net_r") is not None]
    gp = sum(r["net_pnl"] for r in wins)
    gl = -sum(r["net_pnl"] for r in losses)
    cum = peak = dd = 0.0
    cum_rs = peak_rs = dd_rs = 0.0
    streak = max_streak = 0
    for r in sorted(rows, key=lambda x: x.get("exit_ts") or ""):
        cum += r.get("net_r") or 0.0
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        cum_rs += r["net_pnl"] or 0.0
        peak_rs = max(peak_rs, cum_rs)
        dd_rs = max(dd_rs, peak_rs - cum_rs)
        if round(r["net_pnl"] or 0, 2) < 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0
    mfe = [r["mfe_r"] for r in rows if r.get("mfe_r") is not None]
    mae = [r["mae_r"] for r in rows if r.get("mae_r") is not None]
    dur = [r["duration_s"] for r in rows if r.get("duration_s") is not None]
    charges = sum(r["charges"] or 0.0 for r in rows)
    out.update({
        "wins": len(wins), "losses": len(losses), "breakeven": be,
        "win_rate": _f(len(wins) / n), "gross_win_rate": _f(sum(1 for g in gross if round(g, 2) > 0) / n),
        "gross_pnl": _f(sum(gross)), "net_pnl": _f(sum(net)), "charges": _f(charges),
        "total_net_r": _f(sum(nr)), "total_gross_r": _f(sum(gr)),
        "avg_win_r": _f(statistics.mean(win_r)) if win_r else None,
        "avg_loss_r": _f(statistics.mean(loss_r)) if loss_r else None,
        "realized_rr": _f(statistics.mean(win_r) / abs(statistics.mean(loss_r))) if win_r and loss_r else None,
        "profit_factor": _f(gp / gl) if gl > 0 else None,
        "expectancy_net_r": _f(statistics.mean(nr)) if nr else None,
        "expectancy_gross_r": _f(statistics.mean(gr)) if gr else None,
        "expectancy_net_rs": _f(sum(net) / n),
        "max_drawdown_r": _f(dd), "max_drawdown_rs": _f(dd_rs), "max_consecutive_losses": max_streak,
        "avg_duration_s": _f(statistics.mean(dur)) if dur else None,
        "avg_mfe_r": _f(statistics.mean(mfe)) if mfe else None, "avg_mae_r": _f(statistics.mean(mae)) if mae else None,
        "mfe_r_quartiles": [_f(x) for x in statistics.quantiles(mfe, n=4)] if len(mfe) >= 4 else None,
        "mae_r_quartiles": [_f(x) for x in statistics.quantiles(mae, n=4)] if len(mae) >= 4 else None,
        "charges_pct_of_gross_abs": _f(charges / sum(abs(g) for g in gross) * 100) if any(gross) else None,
        **{f"pct_reached_{k}r": _f(sum(r.get(f"reached_{k}r") or 0 for r in rows) / n) for k in (1, 2, 3, 4, 5)},
        "ambiguous_trades": sum(r.get("ambiguous") or 0 for r in rows),
    })
    return out


def group_metrics(rows: list[dict], key) -> list[dict]:
    groups: dict = defaultdict(list)
    for r in rows:
        groups[key(r)].append(r)
    return [{"group": g, **metrics(rs)} for g, rs in sorted(groups.items(), key=lambda kv: str(kv[0]))]


def _time_bucket(r: dict) -> str:
    ts = r.get("entry_ts") or r.get("signal_ts")
    if not ts:
        return "unknown"
    t = datetime.fromisoformat(ts)
    m = (t.hour * 60 + t.minute) // 30 * 30
    return f"{m // 60:02d}:{m % 60:02d}"


def _details(r: dict) -> dict:
    d = r.get("details")
    if isinstance(d, str):
        try:
            return json.loads(d)
        except ValueError:
            return {}
    return d or {}


def _market_bucket(r: dict) -> str:
    ind = _details(r).get("indicators", {}).get("15m") or []
    adx = ind[-1].get("adx") if ind else None
    if adx is None:
        return "unknown"
    return "15m ADX < 20" if adx < 20 else "15m ADX 20-30" if adx <= 30 else "15m ADX > 30"


def filter_effectiveness(rows: list[dict]) -> list[dict]:
    """For each filter, compare trades it would have passed vs blocked. Uses
    baseline-entry trades (all filters are evaluated and recorded for every
    trade, whether or not they were enforced)."""
    out = []
    for code in "ABCDEFGHIJ":
        for verdict in (True, False):
            sub = [r for r in rows if _details(r).get("filters", {}).get(code, {}).get("passed") is verdict]
            out.append({"filter": code, "would_pass": verdict, **metrics(sub)})
    return out


def _csv(rows: list[dict]) -> str:
    if not rows:
        return ""
    keys: list[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in r.items()})
    return buf.getvalue()


REPORTS = ("trades", "by_stock", "by_variant", "by_entry_mode", "by_exit_mode", "by_time_window",
           "market_conditions", "filter_effectiveness")


def build(rows: list[dict], name: str) -> list[dict]:
    if name == "trades":
        return rows
    if name == "by_stock":
        return group_metrics(rows, lambda r: (r["mode"], r["symbol"]))
    if name == "by_variant":
        return group_metrics(rows, lambda r: (r["mode"], r["variant"]))
    if name == "by_entry_mode":
        return group_metrics([r for r in rows if r["variant"] in ("V0", "E1", "E2")], lambda r: r["entry_mode"])
    if name == "by_exit_mode":
        return group_metrics([r for r in rows if r["variant"] in ("V0", "X1", "X2", "X3", "X4", "X5")],
                             lambda r: r["exit_mode"])
    if name == "by_time_window":
        return group_metrics(rows, lambda r: (r["mode"], _time_bucket(r)))
    if name == "market_conditions":
        return group_metrics(rows, lambda r: (r["mode"], _market_bucket(r)))
    if name == "filter_effectiveness":
        return filter_effectiveness([r for r in rows if r["variant"] == "V0"])
    raise ValueError(f"unknown report {name}")


def report_csv(rows: list[dict], name: str) -> str:
    return _csv(build(rows, name))


def summary_markdown(rows: list[dict], title: str = "MTF_ADX_PULLBACK_V1 report") -> str:
    lines = [f"# {title}", "", f"Generated {datetime.now():%Y-%m-%d %H:%M}.", ""]
    lines += ["Results marked SHADOW or REPLAY are hypothetical (virtual fills). Only REAL rows are broker "
              "executions (paper broker in paper mode).",
              f"Samples under {MIN_SAMPLE} trades are early screening only and prove nothing about profitability.",
              "Realized R:R (average win / average loss) is not the theoretical 3R-5R target.", ""]
    for mode in ("REAL", "SHADOW", "REPLAY"):
        sub = [r for r in rows if r["mode"] == mode]
        if not sub:
            continue
        lines += [f"## {mode}", "", "| Variant | Trades | Win rate | Net R | Expectancy R | PF | Max DD R | Real. R:R | 3R hit |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for g in group_metrics(sub, lambda r: r["variant"]):
            flag = " ⚠ small sample" if g["sample_warning"] else ""
            lines.append(f"| {g['group']}{flag} | {g['trades']} | {_pct(g.get('win_rate'))} | {g.get('total_net_r')} | "
                         f"{g.get('expectancy_net_r')} | {g.get('profit_factor')} | {g.get('max_drawdown_r')} | "
                         f"{g.get('realized_rr')} | {_pct(g.get('pct_reached_3r'))} |")
        lines.append("")
    return "\n".join(lines)


def _pct(x):
    return "-" if x is None else f"{x * 100:.0f}%"


def write_all(rows: list[dict], out_dir: str | Path) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in REPORTS:
        p = out / f"{name}.csv"
        p.write_text(report_csv(rows, name))
        paths.append(p)
    p = out / "summary.md"
    p.write_text(summary_markdown(rows))
    paths.append(p)
    return paths


def load_rows(db, mode: str | None = None, run_mode: str | None = None) -> list[dict]:
    sql = "SELECT * FROM trades WHERE 1=1"
    args: list = []
    if mode:
        sql += " AND mode=?"
        args.append(mode)
    if run_mode:
        sql += " AND run_mode=?"
        args.append(run_mode)
    rows = db.query(sql + " ORDER BY exit_ts", tuple(args))
    for r in rows:
        r["details"] = _details(r)
    return rows
