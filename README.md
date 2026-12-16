# AlgoTrade

A personal intraday algo trading app for Indian markets on Zerodha (Kite Connect). It's built for one person: one process, Python, the official `kiteconnect` library and SQLite. There's no HFT and no heavy infrastructure.

It ships one strategy, **MTF_ADX_PULLBACK_V1**: a BUY-only multi-timeframe ADX trend-pullback strategy for NSE equity (MIS), tested with 1 share per trade and at most 10 real trades per stock before a manual review. Shadow variants run alongside it and trade virtually so filters and entry/exit modes can be compared without risking money.

**Paper trading is the default.** In paper mode the app uses live Kite market data and simulates the fills. Live order placement needs two things: `mode = "live"` in the config **and** `ALGOTRADE_ALLOW_LIVE=I_ACCEPT_REAL_MONEY_RISK` in the environment. Even then every stock starts disabled for real trading and must be enabled one by one on the dashboard.

**Nothing here has shown a profit.** The only replay so far ran on synthetic random-walk data, which can't say anything about real edge. See [docs/testing.md](docs/testing.md).

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                                   # 139 offline tests, no network, no broker

cp config.example.toml config.toml       # edit holidays, risk limits, which stocks are enabled
                                       # create .env beside config.toml with KITE_API_KEY and KITE_API_SECRET
python -m algotrade login                # daily: saves the access token to data/
python -m algotrade run                  # paper mode; dashboard at http://127.0.0.1:8765
python -m algotrade status               # today's persisted risk state and trade journal
python -m algotrade report               # CSV reports + summary.md from data/strategy.sqlite
python -m algotrade replay --from 2026-09-01 --to 2026-12-15   # historical replay from Kite 1-minute data
python -m algotrade replay --csv-dir path/to/csvs              # ... or from <SYMBOL>.csv files
```

Optional Telegram alerts: set `ALGOTRADE_TELEGRAM_TOKEN` and `ALGOTRADE_TELEGRAM_CHAT_ID`.
The CLI loads a `.env` file beside the selected config file; `.env` is git-ignored. Keep credentials there, not in `config.toml`.

## Documentation

| Doc | What it covers |
|---|---|
| [docs/strategy.md](docs/strategy.md) | Exact entry, stop and exit rules, filters A–J, shadow variants, journal reason codes |
| [docs/indicators.md](docs/indicators.md) | SMA, Wilder ADX/DI/ATR, VWAP, candle alignment, warm-up |
| [docs/lifecycle.md](docs/lifecycle.md) | Per-stock statuses, the 10-trade quota, approval, dashboard controls |
| [docs/risk.md](docs/risk.md) | Risk limits, broker-side protective stops, square-off, restart and failure handling |
| [docs/config.md](docs/config.md) | Every configuration key and its default |
| [docs/testing.md](docs/testing.md) | Test suite, replay method, reports, synthetic replay results |
| [docs/assumptions.md](docs/assumptions.md) | Interpretations, deviations and open questions |

## Layout

```
algotrade/
  marketdata/   candles (tick→candle, 09:15-anchored buckets), store, feed health, Kite feed + backfill
  strategy/     Strategy/Signal/StrategyContext framework, stops, option selection
  strategies/mtf_adx/   the MTF_ADX_PULLBACK_V1 strategy:
                params, conditions, filters, exits, executors (real + virtual),
                core (per-variant state machine), strategy (wiring), persistence, reports
  execution/    order engine (fills, protective SL, exits, P&L), paper broker, Kite broker, validation, charges
  risk/         limits, kill switch, persistence, square-off
  indicators.py SMA, Wilder DMI/ATR, session VWAP, indicator snapshots
  replay.py     deterministic historical replay sharing the live strategy code
  dashboard.py  local web dashboard (127.0.0.1 only, CSRF token on every POST)
  app.py        single-threaded event loop and wiring
```

Run conda activate algotrade every time you open a new Anaconda Prompt to work on the app. After that the python -m algotrade ... commands work as written.