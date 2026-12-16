"""CLI:  python -m algotrade {login,run,status} --config config.toml"""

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


def _strategy_cfg(cfg) -> dict:
    for sc in cfg.strategies:
        if "mtf_adx" in sc["class"]:
            return sc
    sys.exit("No MTF_ADX_PULLBACK strategy configured")


def _report(cfg, a) -> None:
    from .strategies.mtf_adx import reports
    from .strategies.mtf_adx.persistence import StrategyDB

    db_path = Path(cfg.data_dir) / "strategy.sqlite"
    db = StrategyDB(db_path, cfg.mode)
    rows = reports.load_rows(db, a.mode)
    out = a.out or str(Path(cfg.data_dir) / "reports")
    paths = reports.write_all(rows, out)
    print(f"{len(rows)} trades -> {out}")
    for p in paths:
        print("  ", p)


def _replay(cfg, a) -> None:
    from datetime import datetime as dt

    from .clock import IST
    from .replay import fetch_kite_minutes, load_csv, run_replay
    from .strategies.mtf_adx import reports
    from .strategies.mtf_adx.params import parse_params, parse_variants
    from .strategies.mtf_adx.persistence import StrategyDB

    sc = _strategy_cfg(cfg)
    params = dict(sc.get("params", {}))
    watch = params.pop("watchlist", [])
    variants = parse_variants(params.pop("shadow_variants", None))
    params.pop("db_path", None)
    p = parse_params(params)
    if a.csv_dir:
        data = {f.stem: load_csv(f, i) for i, f in enumerate(sorted(Path(a.csv_dir).glob("*.csv")))}
    elif a.date_from and a.date_to:
        from kiteconnect import KiteConnect

        from .execution.kite_broker import instrument_from_kite
        kite = KiteConnect(api_key=os.environ[cfg.kite_api_key_env])
        kite.set_access_token(Path(cfg.kite_access_token_file).read_text().strip())
        master = {f"{d['exchange']}:{d['tradingsymbol']}": instrument_from_kite(d) for d in kite.instruments("NSE")}
        insts = {w["symbol"].split(":")[1]: master[w["symbol"]] for w in watch}
        data = fetch_kite_minutes(kite, insts, dt.fromisoformat(a.date_from).replace(tzinfo=IST),
                                  dt.fromisoformat(a.date_to).replace(tzinfo=IST))
    else:
        sys.exit("replay needs --csv-dir or --from/--to")
    out = Path(a.out or Path(cfg.data_dir) / "replay")
    out.mkdir(parents=True, exist_ok=True)
    db = StrategyDB(out / "replay.sqlite", "replay")
    res = run_replay(data, p, variants, cfg.charges, db, oos_fraction=a.oos, square_off=cfg.session.square_off)
    rows = res.trades
    reports.write_all(rows, out)
    for seg in ("IN_SAMPLE", "OUT_OF_SAMPLE"):
        (out / f"by_variant_{seg.lower()}.csv").write_text(
            reports.report_csv([r for r in rows if r["sample"] == seg], "by_variant"))
    print(f"{len(data)} symbols, {len(res.days)} days, {len(rows)} hypothetical trades; "
          f"out-of-sample from {res.in_sample_end}. Reports in {out}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="algotrade")
    p.add_argument("command", choices=["login", "run", "status", "report", "replay"])
    p.add_argument("--config", default="config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--out", help="report/replay output directory (default data/reports or data/replay)")
    p.add_argument("--mode", choices=["REAL", "SHADOW", "REPLAY"], help="report: only this trade mode")
    p.add_argument("--csv-dir", help="replay: directory of <SYMBOL>.csv 1-minute files")
    p.add_argument("--from", dest="date_from", help="replay from Kite history: start date YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", help="replay from Kite history: end date YYYY-MM-DD")
    p.add_argument("--oos", type=float, default=0.3, help="replay: out-of-sample fraction of trading days")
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
    else:
        from .app import run
        run(cfg)


if __name__ == "__main__":
    main()
