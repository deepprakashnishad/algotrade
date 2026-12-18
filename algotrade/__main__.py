"""CLI:  python -m algotrade {login,run,dashboard,status,report,replay,scan,pipeline} --config config.toml"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from .clock import SystemClock
from .config import load_config


def _login(cfg) -> None:
    from kiteconnect import KiteConnect
    print(cfg)
    api_key = os.environ.get(cfg.kite_api_key_env)
    secret = os.environ.get("KITE_API_SECRET")
    if not api_key or not secret:
        sys.exit(f"Set {cfg.kite_api_key_env} and KITE_API_SECRET")
    kite = KiteConnect(api_key=api_key)
    print("1. Open this URL and log in:\n  ", kite.login_url())
    print("2. Copy the request_token from the redirect URL and paste it here.")
    req = input("request_token: ").strip()
    session = kite.generate_session(req, api_secret=secret)
    path = Path(cfg.kite_access_token_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(session["access_token"])
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    print(f"Access token saved to {path} (valid until ~6 AM tomorrow).")


def _status(cfg) -> None:
    from .risk.store import RiskStore

    store = RiskStore(Path(cfg.data_dir) / "risk.sqlite")
    day = SystemClock().now().date().isoformat()
    s = store.load(day)
    print(json.dumps({"day": s.day, "trades": s.trades, "realized_net": round(s.realized, 2),
                      "charges": round(s.charges, 2), "kill_switch": s.kill, "kill_reason": s.kill_reason,
                      "locked_limits": s.limits, "trades_list": store.trades(day)}, indent=2, default=str))


def _strategy_cfg(cfg, name: str | None) -> dict:
    if not cfg.strategies:
        sys.exit("No [[strategies]] in the config")
    found = [sc for sc in cfg.strategies if name in (None, sc["name"])]
    if not found:
        sys.exit(f"No strategy called {name!r}; the config has {', '.join(sc['name'] for sc in cfg.strategies)}")
    return found[0]


def _report(cfg, a) -> None:
    from . import reports
    from .journal import StrategyDB

    from .app import journal_path

    db = StrategyDB(journal_path(cfg), cfg.mode, cfg.sessions())
    rows = reports.load_rows(db, a.mode)
    out = a.out or str(Path(cfg.data_dir) / "reports")
    paths = reports.write_all(rows, out)
    print(f"{len(rows)} trades -> {out}")
    for p in paths:
        print("  ", p)


def _replay(cfg, a) -> None:
    from .replay_runs import RunRecord, new_run_dir
    from .strategy.instances import selected_profiles

    if not a.csv_dir and not (a.date_from and a.date_to):
        sys.exit("replay needs --csv-dir or --from/--to")
    sc = _strategy_cfg(cfg, a.strategy)
    a.strategy = sc["name"]
    a.profile = a.profile or selected_profiles(sc.get("params", {}))[0]
    out = Path(a.out) if a.out else new_run_dir(Path(cfg.data_dir) / "replay", a.profile, SystemClock().now())
    out.mkdir(parents=True, exist_ok=True)
    started = SystemClock().now().isoformat(timespec="seconds")
    label = "REAL" if not a.csv_dir else "SYNTHETIC" if a.synthetic else "CSV_UNVERIFIED"
    record = RunRecord(out)
    if record.meta.get("status") != "queued":  # not created by the dashboard: a new run, even in an old folder
        record.meta = {"created_at": started}
    record.update(status="running", started_at=started, source="csv" if a.csv_dir else "kite", strategy=a.strategy,
                  profile=a.profile,
                  oos=a.oos, data_label=label, csv_dir=a.csv_dir, **{"from": a.date_from, "to": a.date_to})
    try:
        _run_replay_into(cfg, a, sc, out, record)
    except KeyboardInterrupt:
        record.update(status="cancelled")
        raise
    except BaseException as exc:
        record.update(status="failed", error=str(exc) or type(exc).__name__)
        raise


def _run_replay_into(cfg, a, sc: dict, out: Path, record) -> None:
    from datetime import date, time

    from . import reports
    from .app import strategy_symbols
    from .journal import StrategyDB
    from .marketdata.kite_feed import HISTORY_TIMEFRAMES
    from .models import Instrument, InstrumentType
    from .replay import data_quality, fetch_history, load_csv, run_replay
    from .strategy.engine import load_strategy_class
    from .strategy.instances import SELECTORS, profile_params, replay_instance, strategy_id
    from .strategy_replay import run_strategy_replay
    from .timeframes import DAY_MIN

    sessions = cfg.sessions()
    klass = load_strategy_class(sc["class"])
    inst = replay_instance(sc, klass, cfg.trading_profiles, a.profile, a.timeframe)
    profile = inst.profile
    need = klass.history_candles(inst.params)
    candles: dict[int, int] = {}
    for role, tf in inst.timeframes.items():
        if tf.minutes not in HISTORY_TIMEFRAMES:
            sys.exit(f"Kite has no {tf} history for {role}")
        candles[tf.minutes] = max(candles.get(tf.minutes, 0), need[role])
    settings = {"virtual_slippage_ticks": cfg.paper.slippage_ticks, "variants": ["V0"]}
    if klass.own_journal:  # MTF_ADX_PULLBACK: shadow variants and its own rules
        from .strategies.mtf_adx.core import entry_rules
        from .strategies.mtf_adx.params import parse_params, parse_variants, with_profile_window

        params = {k: v for k, v in inst.params.items() if k not in ("watchlist", "db_path", *SELECTORS)}
        variants = parse_variants(params.pop("shadow_variants", None))
        p = parse_params(with_profile_window(params, profile))
        if a.variants:
            wanted = set(a.variants.split(","))
            unknown = wanted - {"V0"} - {v.id for v in variants}
            if unknown:
                sys.exit(f"unknown variants {sorted(unknown)}")
            variants = [v for v in variants if v.id in wanted]
        settings = {"virtual_slippage_ticks": p.virtual_slippage_ticks, "entry_rules": entry_rules(p),
                    "variants": ["V0", *(v.id for v in variants if v.id != "V0")]}
    research = {}
    if not klass.own_journal and a.variants and a.variants != "V0":
        offered = klass.research_variants(sessions.names)
        wanted = list(offered) if a.variants == "all" else a.variants.split(",")
        if not offered:
            sys.exit(f"{sc['name']} has no variants")
        if unknown := [v for v in wanted if v not in offered]:
            sys.exit(f"unknown variants {unknown}; use all or some of {list(offered)}")
        research = {v: offered[v] for v in wanted}
        if research and a.compare_sessions:
            sys.exit("choose either --variants or --compare-sessions")
        if any(v.get("allowed_sessions") is not None for v in research.values()) and not sessions.enabled:
            sys.exit("variants limited to a market session need market_sessions.enabled = true")
    if klass.own_journal and a.index_points:
        sys.exit(f"{sc['name']} can't be replayed on an index")
    # A comparison replays every session, whatever the config allows; otherwise the config decides.
    gate = sessions.gate(None if a.compare_sessions else sessions.allowed(sc, profile))
    if a.compare_sessions and not sessions.enabled:
        sys.exit("--compare-sessions needs market_sessions.enabled = true")
    execution = min(candles)
    longest_bar = klass.longest_replay_bar(profile)
    if (gate.active or a.compare_sessions or research) and execution < DAY_MIN:  # no bar may contain the end of a session
        longest_bar = sessions.replay_bar(min(execution, longest_bar or execution), HISTORY_TIMEFRAMES)
    native, first = None, None
    if a.csv_dir:
        data = {f.stem: load_csv(f, i) for i, f in enumerate(sorted(Path(a.csv_dir).glob("*.csv")))}
        insts = {sym: Instrument(900000 + i, sym, "NSE", InstrumentType.EQ, 1, 0.05) for i, sym in enumerate(data)}
    else:
        from kiteconnect import KiteConnect

        from .execution.kite_broker import instrument_from_kite
        first, last = date.fromisoformat(a.date_from), date.fromisoformat(a.date_to)
        if first > last:
            sys.exit("--from must not be after --to")
        kite = KiteConnect(api_key=os.environ[cfg.kite_api_key_env])
        kite.set_access_token(Path(cfg.kite_access_token_file).read_text().strip())
        symbols = strategy_symbols(cfg, sc)
        if not symbols:
            sys.exit(f"{sc['name']} has no symbols")
        master = {}
        for exchange in {s.split(":")[0] for s in symbols}:
            master |= {i.key: i for i in map(instrument_from_kite, kite.instruments(exchange))}
        missing = [s for s in symbols if s not in master]
        if missing:
            sys.exit(f"Not in the Kite instrument master: {missing}")
        insts = {s.split(":")[1]: master[s] for s in symbols}
        data, native = fetch_history(kite, insts, first, last, candles, SystemClock().now(),
                                     on_progress=lambda n, total: record.progress("download", n, total),
                                     longest_bar=longest_bar)
    record.update(data_quality=data_quality(data, first), index_points=a.index_points)
    record.update(symbols=sorted(data), timeframes={role: str(tf) for role, tf in inst.timeframes.items()},
                  strategy_id=strategy_id(sc, klass), strategy_version=klass.version, overnight=profile.overnight,
                  allowed_sessions=sorted(gate.allowed, key=sessions.names.index) if gate.active else None,
                  square_off=None if profile.overnight else f"{cfg.session.square_off:%H:%M}", **settings)

    def one(folder: Path, gate, phase: str, shadows: bool = True, inst=inst):
        folder.mkdir(exist_ok=True)
        db = StrategyDB(folder / "replay.sqlite", "replay", sessions)

        def progress(n: int, total: int) -> None:
            record.progress(phase, n, total)

        try:
            db.clear_replay()
            if klass.own_journal:
                return run_replay(data, p, variants if shadows else [], cfg.charges, db, oos_fraction=a.oos,
                                  square_off=cfg.session.square_off, profile=profile, native=native, trade_from=first,
                                  on_progress=progress, gate=gate)
            logging.getLogger("algotrade.strategy").setLevel(logging.WARNING)  # dropped signals are counted instead
            windows = [(time.fromisoformat(x), time.fromisoformat(y)) for x, y in sc.get("windows", [])]
            return run_strategy_replay(klass, inst, strategy_id(sc, klass), cfg, insts, data, native, first, db, a.oos,
                                       data_dir=str(folder), windows=windows, on_progress=progress,
                                       index_points=a.index_points, gate=gate)
        finally:
            db.close()

    res = one(out, gate, "replay")
    rows = res.trades
    baseline = sum(r["variant"] == "V0" for r in rows)
    record.update(signals=res.signals, signal_trades=baseline, not_traded=res.rejections)
    if res.candles_checked is not None:
        record.update(candles_checked=res.candles_checked, rule_passes=res.rule_passes)
    reports.write_all(rows, out, record.meta)
    if a.compare_sessions:
        from . import session_report

        runs = {session_report.ALL: res}
        for name in sessions.names:
            runs[name] = one(out / f"session-{name}", sessions.gate(frozenset([name])), f"session {name}", False)
            reports.write_all(runs[name].trades, out / f"session-{name}")
        comparison = session_report.compare(runs, sessions)
        session_report.write(comparison, out)
    if research:
        runs, folders = {}, {}
        for name, v in research.items():
            base = profile_params(sc.get("params", {}), profile.name, klass.shared_params)
            entry = {**sc, "params": _merged(base, v["params"])}
            own = v.get("allowed_sessions")
            folders[name] = out / f"variant-{name}"
            runs[name] = one(folders[name], gate if own is None else sessions.gate(sessions.check_names(own)),
                             f"variant {name}", inst=replay_instance(entry, klass, cfg.trading_profiles, a.profile,
                                                                     a.timeframe))
            reports.write_all(runs[name].trades, folders[name])
        text = klass.research_report(runs, folders, {
            "bars": data, "native": native or {}, "timeframes": inst.timeframes, "params": inst.params,
            "sessions": sessions, "trade_from": first, "variants": research, "label": record.meta.get("data_label"),
            "strategy": f"{strategy_id(sc, klass)} {klass.version}", "profile": profile.name}, out)
        record.update(research_variants=list(research))
    for seg in ("IN_SAMPLE", "OUT_OF_SAMPLE"):
        (out / f"by_variant_{seg.lower()}.csv").write_text(
            reports.report_csv([r for r in rows if r["sample"] == seg], "by_variant"), encoding="utf-8", newline="")
    record.update(status="completed", finished_at=SystemClock().now().isoformat(timespec="seconds"),
                  trades=len(rows), days=len(res.days), out_of_sample_from=res.in_sample_end)
    print(f"{len(data)} symbols, {len(res.days)} days, {len(rows)} hypothetical trades; "
          f"out-of-sample from {res.in_sample_end}. Reports in {out}")
    checked = "" if res.candles_checked is None else f"V0: {res.candles_checked} red candles in entry hours, "
    print(f"{checked}{res.signals} signals, {baseline} trades."
          + "".join(f"\n  {n} not traded: {why}" for why, n in res.rejections.items()))
    if a.compare_sessions:
        print("\n" + session_report.markdown(comparison))
    if research:
        print("\n" + text)


def _scan(cfg, a) -> None:
    """Opportunity Scanner: reads prices and prints a list. It has no connection to orders."""
    from datetime import date

    from . import opportunity as op
    from .opportunity_scan import KitePrices, explain, retry, symbols_from

    wanted = symbols_from(a.symbols.split(",")) if a.symbols else None
    try:
        if a.csv_dir:
            files = {f.stem: f for f in sorted(Path(a.csv_dir).glob("*.csv"))}
            if "NIFTY_50" not in files:
                sys.exit(f"{a.csv_dir} has no NIFTY_50.csv")
            index = op.load_csv(files.pop("NIFTY_50"))
            names = [s.split(":")[1] for s in wanted] if wanted else list(files)
            if missing := [s for s in names if s not in files]:
                sys.exit(f"No file for {missing}")
            load = lambda name: op.load_csv(files[name])
        else:
            try:
                prices = KitePrices(cfg, SystemClock()).open(wanted, date.fromisoformat(a.date) if a.date else None)
                index = prices.days(op.INDEX)
            except Exception as exc:
                sys.exit(explain(exc))
            names = [s.split(":")[1] for s in prices.symbols]
            load = lambda name: retry(lambda: prices.days(f"NSE:{name}"))
        day, at = op.latest(index, a.date, a.at)
    except ValueError as exc:
        sys.exit(str(exc))
    found, skipped = [], []
    for n, name in enumerate(names, 1):  # one at a time: 200 stocks don't fit in memory comfortably
        print(f"\r{n} of {len(names)}", end="", file=sys.stderr, flush=True)
        try:
            got, not_judged = op.scan({name: load(name)}, index, day, at)
        except ValueError as exc:
            sys.exit(str(exc))
        except Exception as exc:
            if type(exc).__name__ == "TokenException":
                sys.exit(explain(exc))
            print(f"\r{name}: no prices ({type(exc).__name__})", file=sys.stderr)
            continue
        found, skipped = found + got, skipped + not_judged
    print(file=sys.stderr)
    print(op.text(sorted(found, key=op.order), skipped, day, at))


def _pipeline(cfg, a) -> None:
    """Runs a saved scanner pipeline and prints the stocks left. No connection to orders."""
    from datetime import date

    from .dashboard import _watchlist
    from .opportunity_scan import KitePrices, explain
    from .scanners.kinds import KINDS
    from .scanners.pipeline import PipelineJob, Step, run, text
    from .scanners.store import ScannerStore, StoreError

    if not sys.stdout.isatty():  # Windows would write a file in a code page without the rupee sign
        sys.stdout.reconfigure(encoding="utf-8")
    clock = SystemClock()
    job = PipelineJob(KitePrices(cfg, clock), clock, ScannerStore(Path(cfg.data_dir) / "scanners.json"), lambda: _watchlist(cfg))
    try:
        day = date.fromisoformat(a.date) if a.date else None
        at = job.at({"time": a.time}, day)
        if a.kind:
            if a.kind not in KINDS:
                sys.exit(f"No scanner {a.kind!r}. There are: {', '.join(KINDS)}")
            name = KINDS[a.kind].title
            steps, symbols = [Step.of({"id": a.kind, "name": name, "kind": a.kind, "params": {}})], None
        else:
            saved = job.store.all()["pipelines"]
            if not a.name:
                print("\n".join(p["name"] for p in saved) or "No pipeline saved yet. Make one on the dashboard's Scanners page.")
                return
            chosen = next((p for p in saved if p["name"].casefold() == a.name.casefold()), None)
            if chosen is None:
                sys.exit(f"No pipeline {a.name!r}")
            name, plan, steps = job.resolve({"id": chosen["id"]})
            symbols = job.symbols(plan)
    except (ValueError, StoreError) as exc:
        sys.exit(str(exc))
    show = lambda done, total: print(f"\r{done} of {total}", end="", file=sys.stderr, flush=True)
    try:
        found = run(job.prices.open(symbols, day), steps, day, show, at)
    except Exception as exc:
        sys.exit(explain(exc))
    print(file=sys.stderr)
    print(text({"name": name, **found}))


def _merged(params: dict, over: dict) -> dict:
    """``over`` on top of ``params``, tables merged key by key."""
    out = dict(params)
    for k, v in over.items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="algotrade")
    p.add_argument("command", choices=["login", "run", "dashboard", "status", "report", "replay", "scan", "pipeline"])
    p.add_argument("--config", default="config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--out", help="report/replay output directory (default data/reports, or a new folder in data/replay)")
    p.add_argument("--mode", choices=["REAL", "SHADOW", "REPLAY"], help="report: only this trade mode")
    p.add_argument("--csv-dir", help="replay: directory of <SYMBOL>.csv 1-minute files; scan: 15-minute files with NIFTY_50.csv")
    p.add_argument("--synthetic", action="store_true", help="replay: label the --csv-dir data as synthetic")
    p.add_argument("--variants", help="replay: comma-separated variant ids. Shadow variants: V0 always runs, default all. "
                        "A strategy with research variants: all or a list; default none")
    p.add_argument("--from", dest="date_from", help="replay from Kite history: start date YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", help="replay from Kite history: end date YYYY-MM-DD, included")
    p.add_argument("--oos", type=float, default=0.3, help="replay: out-of-sample fraction of trading days")
    p.add_argument("--strategy", help="replay: name of the [[strategies]] entry (default: the first)")
    p.add_argument("--profile", help="replay: scalping, intraday, swing or long-term (default: the strategy's first)")
    p.add_argument("--index-points", action="store_true",
                   help="replay: follow signals on an index as hypothetical points, without charges")
    p.add_argument("--timeframe", help="replay: candle of a strategy that uses one, for example 15m")
    p.add_argument("--compare-sessions", action="store_true",
                   help="replay: also replay each market session on its own and compare them")
    p.add_argument("--symbols", help="scan: comma-separated NSE stocks (default: every stock with futures and options)")
    p.add_argument("--date", help="scan, pipeline: day YYYY-MM-DD (default: the last one)")
    p.add_argument("--time", help="pipeline: look at the day as it was at HH:MM, for example 11:07 (default: its end, or now)")
    p.add_argument("--name", help="pipeline: the saved pipeline to run (default: list them)")
    p.add_argument("--kind", help="pipeline: run this one scanner with its default settings on all F&O stocks, for example liquidity")
    p.add_argument("--at", choices=["09:45", "11:15", "13:15"], help="scan: time of day (default: the last one that has passed)")
    a = p.parse_args(argv)
    load_dotenv(Path(a.config).resolve().parent / ".env")
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(a.config)
    if a.command == "login":
        _login(cfg)
    elif a.command == "status":
        _status(cfg)
    elif a.command == "report":
        _report(cfg, a)
    elif a.command == "replay":
        _replay(cfg, a)
    elif a.command == "scan":
        _scan(cfg, a)
    elif a.command == "pipeline":
        _pipeline(cfg, a)
    elif a.command == "dashboard":
        from .dashboard import serve_offline
        serve_offline(cfg, a.config)
    else:
        from .app import run
        run(cfg, a.config)


if __name__ == "__main__":
    main()
