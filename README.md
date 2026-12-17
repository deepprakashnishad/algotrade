# AlgoTrade

A personal algo trading app for Indian markets on Zerodha (Kite Connect). It's built for one person: one process, Python, the official `kiteconnect` library and SQLite. There's no HFT and no heavy infrastructure.

It ships one strategy, **MTF_ADX_PULLBACK_V1**: a BUY-only multi-timeframe ADX trend-pullback strategy for NSE equity, tested with 1 share per trade and at most 10 real trades per stock before a manual review. Shadow variants run alongside it and trade virtually so filters and entry/exit modes can be compared without risking money.

Strategies run on four profiles: **scalping** and **intraday**, which are squared off every day, and **swing** and **long-term**, which are held overnight (paper trading and replay only for now). The candles of each profile are set in the config; see [docs/timeframes.md](docs/timeframes.md).

**Paper trading is the default.** In paper mode the app uses live Kite market data and simulates the fills. Live order placement needs two things: `mode = "live"` in the config **and** `ALGOTRADE_ALLOW_LIVE=I_ACCEPT_REAL_MONEY_RISK` in the environment. Even then every stock starts disabled for real trading and must be enabled one by one on the dashboard.

**Nothing here has shown a profit.** The only replay so far ran on synthetic random-walk data, which can't say anything about real edge. See [docs/testing.md](docs/testing.md).

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                                   # offline tests, no network, no broker

conda activate algotrade
cp config.example.toml config.toml       # edit holidays, risk limits, which stocks are enabled
                                       # create .env beside config.toml with KITE_API_KEY and KITE_API_SECRET
python -m algotrade login                # daily: saves the access token to data/
python -m algotrade run                  # paper mode; dashboard at http://127.0.0.1:8765
python -m algotrade dashboard            # only the dashboard: past trades and replays, no trading
python -m algotrade status               # today's persisted risk state and trade journal
python -m algotrade report               # CSV reports + summary.md from data/strategy.sqlite
python -m algotrade replay --from 2026-09-01 --to 2026-12-15   # historical replay from Kite history
python -m algotrade replay --csv-dir path/to/csvs              # ... or from <SYMBOL>.csv files
python -m algotrade replay --strategy NAME --profile swing --from ... --to ...   # any strategy in config.toml
```

The dashboard page needs one build, and another after every change in `frontend/` (Node.js 20.19+ or 22.12+):

```bash
cd frontend
npm install
npm run build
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
| [docs/timeframes.md](docs/timeframes.md) | Trading profiles, choosing candles, history limits, overnight holding |
| [docs/adding-a-strategy.md](docs/adding-a-strategy.md) | Writing, replaying, journalling and comparing your own strategies |
| [docs/api.md](docs/api.md) | The dashboard's JSON API |

## Layout

```
algotrade/
  marketdata/   candles (tick→candle, 09:15-anchored buckets), store, feed health, Kite feed + backfill
  strategy/     Strategy/Signal/StrategyContext framework, stops, option selection
  strategies/mtf_adx/   the MTF_ADX_PULLBACK_V1 strategy:
                params, conditions, filters, exits, executors (real + virtual),
                core (per-variant state machine), strategy (wiring)
  execution/    order engine (fills, protective SL, exits, P&L), paper broker, Kite broker, validation, charges
  risk/         limits, kill switch, persistence, square-off
  indicators.py SMA, Wilder DMI/ATR, session VWAP, indicator snapshots
  journal.py    SQLite journal of every strategy's trades
  reports.py    metrics, CSV reports and summary
  replay.py     MTF_ADX_PULLBACK's replay, sharing the live strategy code; Kite history and CSV loading
  strategy_replay.py  replay of any other strategy
  replay_runs.py  replay run folders and background replay jobs
  dashboard.py  local web dashboard and JSON API (127.0.0.1 only, CSRF token on every POST)
  web/          the built dashboard page (made by `npm run build`, git-ignored)
  app.py        single-threaded event loop and wiring
frontend/       source of the dashboard page (React, TypeScript); see frontend/README.md
```

Run conda activate algotrade every time you open a new Anaconda Prompt to work on the app. After that the python -m algotrade ... commands work as written.