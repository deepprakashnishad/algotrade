"""CLI:  python -m algotrade {login,run,status} --config config.toml"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from .clock import SystemClock
from .config import load_config


def _login(cfg) -> None:
    from kiteconnect import KiteConnect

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


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="algotrade")
    p.add_argument("command", choices=["login", "run", "status"])
    p.add_argument("--config", default="config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(a.config)
    if a.command == "login":
        _login(cfg)
    elif a.command == "status":
        _status(cfg)
    else:
        from .app import run
        run(cfg)


if __name__ == "__main__":
    main()
