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
        "avg_win_rs": _f(gp / len(wins)) if wins else None, "avg_loss_rs": _f(-gl / len(losses)) if losses else None,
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


def _month(r: dict) -> str:
    return (r.get("trading_date") or "unknown")[:7]


def _direction(r: dict) -> str:
    return {"BUY": "Long", "SELL": "Short"}.get(r.get("direction"), "unknown")


def _session(r: dict) -> str:
    """The market session of the actual entry. Trades from before sessions were recorded stay
    apart: which sessions applied then isn't known."""
    return r.get("entry_session") or "not recorded"


def by_session(rows: list[dict], key=_session) -> list[dict]:
    """Groups in the order of the day."""
    first: dict = {}
    for r in rows:
        t = (r.get("entry_ts") or "")[11:19]
        first[str(key(r))] = min(first.get(str(key(r)), t), t)
    return sorted(group_metrics(rows, key), key=lambda g: first[str(g["group"])])


def strategy_label(r: dict) -> str:
    """One strategy on one profile, and the candles it used: results of different
    timeframes are never mixed."""
    tfs = r.get("timeframes")
    try:
        tfs = json.loads(tfs) if isinstance(tfs, str) else tfs or {}
    except ValueError:
        tfs = {}
    parts = [r.get("strategy_id") or "unknown", r.get("profile"),
             "/".join(tfs[x] for x in ("TREND", "PULLBACK", "EXECUTION") if x in tfs),
             f"then {tfs['FALLBACK']}" if "FALLBACK" in tfs else None]
    return " ".join(p for p in parts if p)


def _details(r: dict) -> dict:
    d = r.get("details")
    if isinstance(d, str):
        try:
            return json.loads(d)
        except ValueError:
            return {}
    return d or {}


def _market_bucket(r: dict) -> str:
    """ADX of the TREND candle, which the journal stores as "15m" on every profile."""
    ind = _details(r).get("indicators", {}).get("15m") or []
    adx = ind[-1].get("adx") if ind else None
    if adx is None:
        return "unknown"
    return "trend ADX < 20" if adx < 20 else "trend ADX 20-30" if adx <= 30 else "trend ADX > 30"


def filter_effectiveness(rows: list[dict]) -> list[dict]:
    """For each filter, compare trades it would have passed vs blocked. Uses
    baseline-entry trades (all filters are evaluated and recorded for every
    trade, whether or not they were enforced). Only MTF_ADX_PULLBACK has filters."""
    rows = [r for r in rows if _details(r).get("filters")]
    if not rows:
        return []
    out = []
    for code in "ABCDEFGHIJ":
        for verdict in (True, False):
            sub = [r for r in rows if _details(r).get("filters", {}).get(code, {}).get("passed") is verdict]
            out.append({"filter": code, "would_pass": verdict, **metrics(sub)})
    return out


def _csv(rows: list[dict], columns: list[str]) -> str:
    """``columns`` are the headers of a report without rows."""
    keys: list[str] = [] if rows else list(columns)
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


REPORTS = ("trades", "by_strategy", "by_stock", "by_variant", "by_entry_mode", "by_exit_mode", "by_time_window", "by_session", "by_month",
           "by_direction", "market_conditions", "filter_effectiveness")


def build(rows: list[dict], name: str) -> list[dict]:
    """Variants are alternative versions of the same setups, and a paper trade has a
    SHADOW copy: adding either up would count one trade many times. So except for the
    reports that compare variants, only V0 counts, and modes are always kept apart."""
    baseline = [r for r in rows if r["variant"] == "V0"]
    if name == "trades":
        return rows
    if name == "by_strategy":
        return group_metrics(baseline, lambda r: (r["mode"], strategy_label(r)))
    if name == "by_stock":
        return group_metrics(baseline, lambda r: (r["mode"], r["symbol"]))
    if name == "by_variant":
        several = len({r.get("strategy_id") for r in rows}) > 1  # V0 of another strategy is another thing
        return group_metrics(rows, lambda r: (r["mode"], r.get("strategy_id"), r["variant"]) if several
                             else (r["mode"], r["variant"]))
    if name == "by_entry_mode":
        return group_metrics([r for r in rows if r["variant"] in ("V0", "E1", "E2")],
                             lambda r: (r["mode"], r["entry_mode"]))
    if name == "by_exit_mode":
        return group_metrics([r for r in rows if r["variant"] in ("V0", "X1", "X2", "X3", "X4", "X5")],
                             lambda r: (r["mode"], r["exit_mode"]))
    if name == "by_time_window":
        return group_metrics(baseline, lambda r: (r["mode"], _time_bucket(r)))
    if name == "by_session":
        return by_session(baseline, lambda r: (r["mode"], _session(r)))
    if name == "by_month":
        return group_metrics(baseline, lambda r: (r["mode"], _month(r)))
    if name == "by_direction":
        return group_metrics(baseline, lambda r: (r["mode"], _direction(r)))
    if name == "market_conditions":
        return group_metrics(baseline, lambda r: (r["mode"], _market_bucket(r)))
    if name == "filter_effectiveness":
        return [{"mode": mode, **g} for mode in sorted({r["mode"] for r in baseline})
                for g in filter_effectiveness([r for r in baseline if r["mode"] == mode])]
    raise ValueError(f"unknown report {name}")


def report_csv(rows: list[dict], name: str) -> str:
    blank = {"net_pnl": 0.0, "gross_pnl": 0.0, "charges": 0.0}
    if name == "trades":
        columns = [*SUMMARY_COLUMNS, "details"]
    else:
        first = ["mode", "filter", "would_pass"] if name == "filter_effectiveness" else ["group"]
        columns = first + list(metrics([blank]))
    return _csv(build(rows, name), columns)


def _funnel_markdown(run: dict) -> list[str]:
    """How many candles and signals a replay saw, and why they didn't become trades."""
    if run.get("signals") is None:
        return []
    lines = ["## From signals to trades", ""]
    if run.get("candles_checked") is not None:
        lines += ["Baseline (V0) only.", "", "| Step | Count |", "|---|---|",
                  f"| Red candles in entry hours | {run['candles_checked']} |",
                  f"| Passed all trend rules | {run['signals']} |"]
    else:
        lines += ["| Step | Count |", "|---|---|", f"| Signals | {run['signals']} |"]
    lines += [f"| Not traded: {why} | {n} |" for why, n in (run.get("not_traded") or {}).items()]
    lines += [f"| Trades | {run.get('signal_trades', 0)} |", ""]
    checked = run.get("candles_checked")
    if checked and run.get("rule_passes"):
        lines += ["How often each trend rule passed on those red candles, strictest first:", "",
                  "| Rule | Passed |", "|---|---|"]
        lines += [f"| {rule} | {_pct(n / checked)} |"
                  for rule, n in sorted(run["rule_passes"].items(), key=lambda kv: kv[1])]
        lines.append("")
    return lines


def summary_markdown(rows: list[dict], title: str = "Trading report", run: dict | None = None) -> str:
    """``run``: the replay's ``run.json``, to explain what did not become a trade."""
    lines = [f"# {title}", "", f"Generated {datetime.now():%Y-%m-%d %H:%M}.", ""]
    lines += ["Results marked SHADOW or REPLAY are hypothetical (virtual fills). Only REAL rows are broker "
              "executions (paper broker in paper mode).",
              f"Samples under {MIN_SAMPLE} trades are early screening only and prove nothing about profitability.",
              "Realized R:R (average win / average loss) is not the theoretical target.", ""]
    if (run or {}).get("index_points"):
        lines += ["**Index points, not money.** An index can't be bought: the trades follow the index level, one unit "
                  "each, without charges. Any instrument that can be traded instead has charges and other prices.", ""]
    if not rows:
        lines += ["**No trades.** The CSV files contain only their column headers.", ""]
    sections = sorted({(("REAL", "SHADOW", "REPLAY").index(r["mode"]), strategy_label(r)) for r in rows})
    for at, label in sections:
        mode = ("REAL", "SHADOW", "REPLAY")[at]
        sub = [r for r in rows if r["mode"] == mode and strategy_label(r) == label]
        lines += [f"## {mode}: {label}", "", "| Variant | Trades | Win rate | Net R | Expectancy R | PF | Max DD R | Real. R:R | 3R hit |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for g in group_metrics(sub, lambda r: r["variant"]):
            flag = " ⚠ small sample" if g["sample_warning"] else ""
            lines.append(f"| {g['group']}{flag} | {g['trades']} | {_pct(g.get('win_rate'))} | {g.get('total_net_r')} | "
                         f"{g.get('expectancy_net_r')} | {g.get('profit_factor')} | {g.get('max_drawdown_r')} | "
                         f"{g.get('realized_rr')} | {_pct(g.get('pct_reached_3r'))} |")
        lines.append("")
    return "\n".join(lines + _funnel_markdown(run or {}))


def _pct(x):
    return "-" if x is None else f"{x * 100:.0f}%"


def write_all(rows: list[dict], out_dir: str | Path, run: dict | None = None) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in REPORTS:
        p = out / f"{name}.csv"
        p.write_text(report_csv(rows, name), encoding="utf-8", newline="")  # csv writes its own line ends
        paths.append(p)
    p = out / "summary.md"
    p.write_text(summary_markdown(rows, run=run), encoding="utf-8")
    paths.append(p)
    return paths


SUMMARY_COLUMNS = (
    "trade_id", "strategy_id", "strategy_version", "variant", "mode", "run_mode", "profile", "timeframes", "token",
    "symbol", "trading_date", "signal_ts", "entry_ts", "exit_ts", "entry_mode", "exit_mode", "qty",
    "theoretical_entry", "entry_price", "exit_price", "initial_stop", "final_stop", "initial_risk", "gross_pnl",
    "charges", "net_pnl", "gross_r", "net_r", "mfe_r", "mae_r", "exit_reason", "duration_s", "reached_1r",
    "reached_2r", "reached_3r", "reached_4r", "reached_5r", "entry_slippage", "exit_slippage", "ambiguous", "direction",
    "signal_session", "entry_session", "exit_session")


def _columns(db) -> list[str]:
    """Journals written before a column existed still load, without it."""
    have = {r["name"] for r in db.query("PRAGMA table_info(trades)")}
    return [c for c in SUMMARY_COLUMNS if c in have] or ["trade_id"]


def load_rows(db, mode: str | None = None, run_mode: str | None = None, details: bool = True) -> list[dict]:
    """Trades in exit order. ``details=False`` skips the large JSON column, which
    only some reports need."""
    sql = f"SELECT {', '.join(_columns(db) + ['details'] * details)} FROM trades WHERE 1=1"
    args: list = []
    if mode:
        sql += " AND mode=?"
        args.append(mode)
    if run_mode:
        sql += " AND run_mode=?"
        args.append(run_mode)
    rows = db.query(sql + " ORDER BY exit_ts", tuple(args))
    if details:
        for r in rows:
            r["details"] = _details(r)
    return rows


def _where(where: dict) -> tuple[str, tuple]:
    """``where`` maps an SQL comparison such as ``"symbol ="`` to its value."""
    return " AND ".join(f"{k} ?" for k in where) or "1=1", tuple(where.values())


def trade_page(db, where: dict, sort: str, descending: bool, limit: int, offset: int) -> tuple[list[dict], int]:
    """One page of trades without details, and the number of matches."""
    columns = _columns(db)
    if sort not in columns:
        raise ValueError(f"cannot sort by {sort!r}; use one of {', '.join(columns)}")
    cond, args = _where(where)
    total = db.query(f"SELECT COUNT(*) AS n FROM trades WHERE {cond}", args)[0]["n"]
    order = "DESC" if descending else "ASC"
    rows = db.query(f"SELECT {', '.join(columns)} FROM trades WHERE {cond} "
                    f"ORDER BY {sort} IS NULL, {sort} {order}, trade_id {order} LIMIT ? OFFSET ?",
                    (*args, limit, offset))
    return rows, total


def performance(db, where: dict, variant: str) -> dict:
    """Metrics for the matching trades. Variants are alternative versions of the
    same setups, so adding them up would count one setup many times: everything
    except ``by_variant`` covers the one ``variant``."""
    cond, args = _where(where)
    rows = db.query(f"SELECT {', '.join(_columns(db))} FROM trades WHERE {cond} ORDER BY exit_ts, trade_id", args)
    mine = [r for r in rows if r["variant"] == variant]
    curve, total_r, peak = [], 0.0, 0.0
    for r in mine:
        total_r += r["net_r"] or 0.0
        peak = max(peak, total_r)
        curve.append({"trade_id": r["trade_id"], "exit_ts": r["exit_ts"], "symbol": r["symbol"], "net_r": r["net_r"],
                      "total_r": _f(total_r), "drawdown_r": _f(total_r - peak)})
    return {"variant": variant, "metrics": metrics(mine), "curve": curve,
            # Variants of different strategies can't be compared, so only for one strategy.
            "by_variant": group_metrics(rows, lambda r: r["variant"]) if len({r.get("strategy_id") for r in rows}) <= 1
            else [],
            "by_strategy": group_metrics(mine, strategy_label),
            "by_symbol": group_metrics(mine, lambda r: r["symbol"]),
            "by_exit_reason": group_metrics(mine, lambda r: r["exit_reason"]),
            "by_time": group_metrics(mine, _time_bucket),
            "by_session": by_session(mine),
            "by_month": group_metrics(mine, _month),
            "by_direction": group_metrics(mine, _direction)}
