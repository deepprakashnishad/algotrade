"""CLI:  python -m algotrade {login,run,dashboard,status,report,replay} --config config.toml"""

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

    db = StrategyDB(journal_path(cfg), cfg.mode)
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
    from .replay import fetch_history, load_csv, run_replay
    from .strategy.engine import load_strategy_class
    from .strategy.instances import SELECTORS, replay_instance, strategy_id
    from .strategy_replay import run_strategy_replay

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
    elif a.variants and a.variants != "V0":
        sys.exit(f"{sc['name']} has no shadow variants")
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
                                     on_progress=lambda n, total: record.progress("download", n, total))
    record.update(symbols=sorted(data), timeframes={role: str(tf) for role, tf in inst.timeframes.items()},
                  strategy_id=strategy_id(sc, klass), strategy_version=klass.version, overnight=profile.overnight,
                  square_off=None if profile.overnight else f"{cfg.session.square_off:%H:%M}", **settings)
    db = StrategyDB(out / "replay.sqlite", "replay")
    try:
        db.clear_replay()
        def progress(n: int, total: int) -> None:
            record.progress("replay", n, total)

        if klass.own_journal:
            res = run_replay(data, p, variants, cfg.charges, db, oos_fraction=a.oos, square_off=cfg.session.square_off,
                             profile=profile, native=native, trade_from=first, on_progress=progress)
        else:
            logging.getLogger("algotrade.strategy").setLevel(logging.WARNING)  # dropped signals are counted instead
            windows = [(time.fromisoformat(x), time.fromisoformat(y)) for x, y in sc.get("windows", [])]
            res = run_strategy_replay(klass, inst, strategy_id(sc, klass), cfg, insts, data, native, first, db, a.oos,
                                      data_dir=str(out), windows=windows, on_progress=progress)
    finally:
        db.close()
    rows = res.trades
    baseline = sum(r["variant"] == "V0" for r in rows)
    record.update(signals=res.signals, signal_trades=baseline, not_traded=res.rejections)
    if res.candles_checked is not None:
        record.update(candles_checked=res.candles_checked, rule_passes=res.rule_passes)
    reports.write_all(rows, out, record.meta)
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


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="algotrade")
    p.add_argument("command", choices=["login", "run", "dashboard", "status", "report", "replay"])
    p.add_argument("--config", default="config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--out", help="report/replay output directory (default data/reports, or a new folder in data/replay)")
    p.add_argument("--mode", choices=["REAL", "SHADOW", "REPLAY"], help="report: only this trade mode")
    p.add_argument("--csv-dir", help="replay: directory of <SYMBOL>.csv 1-minute files")
    p.add_argument("--synthetic", action="store_true", help="replay: label the --csv-dir data as synthetic")
    p.add_argument("--variants", help="replay: comma-separated shadow variant ids (V0 always runs; default all)")
    p.add_argument("--from", dest="date_from", help="replay from Kite history: start date YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", help="replay from Kite history: end date YYYY-MM-DD, included")
    p.add_argument("--oos", type=float, default=0.3, help="replay: out-of-sample fraction of trading days")
    p.add_argument("--strategy", help="replay: name of the [[strategies]] entry (default: the first)")
    p.add_argument("--profile", help="replay: scalping, intraday, swing or long-term (default: the strategy's first)")
    p.add_argument("--timeframe", help="replay: candle of a strategy that uses one, for example 15m")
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
    elif a.command == "dashboard":
        from .dashboard import serve_offline
        serve_offline(cfg, a.config)
    else:
        from .app import run
        run(cfg, a.config)


if __name__ == "__main__":
    main()
