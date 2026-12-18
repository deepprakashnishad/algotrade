# AlgoTrade

A personal algo trading app for Indian markets on Zerodha (Kite Connect). It's built for one person: one process, Python, the official `kiteconnect` library and SQLite. There's no HFT and no heavy infrastructure.

It ships three strategies. **Traffic Light** is a two-candle range breakout ([docs/traffic-light.md](docs/traffic-light.md)), and **Trend Pullback** enters a trend after a pullback on three timeframes ([docs/trend-pullback.md](docs/trend-pullback.md)); both are for replay and paper trading. The main one is **MTF_ADX_PULLBACK_V1**: a BUY-only multi-timeframe ADX trend-pullback strategy for NSE equity, tested with 1 share per trade and at most 10 real trades per stock before a manual review. Shadow variants run alongside it and trade virtually so filters and entry/exit modes can be compared without risking money.

Strategies run on four profiles: **scalping** and **intraday**, which are squared off every day, and **swing** and **long-term**, which are held overnight (paper trading and replay only for now). The candles of each profile are set in the config; see [docs/timeframes.md](docs/timeframes.md).

**Paper trading is the default.** In paper mode the app uses live Kite market data and simulates the fills. Live order placement needs two things: `mode = "live"` in the config **and** `ALGOTRADE_ALLOW_LIVE=I_ACCEPT_REAL_MONEY_RISK` in the environment. Even then every stock starts disabled for real trading and must be enabled one by one on the dashboard.

**Nothing here has shown a profit.** Trend Pullback clearly lost after costs over five years and twelve stocks ([results](docs/trend-pullback-results.md)). The main strategy has far too few trades on real data to judge it, and results on synthetic data can't say anything about real edge. See [docs/testing.md](docs/testing.md).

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
python -m algotrade replay --strategy NAME --from ... --to ... --compare-sessions  # opening, mid and closing compared
python -m algotrade replay --strategy trend_pullback --from ... --to ... --variants all   # its research variants compared
python -m algotrade scan                 # which F&O stocks are likely to move more than usual until 15:00; no signals
python -m algotrade pipeline --kind liquidity # stocks that trade enough, with the reasons for the others
python -m algotrade pipeline --name NAME # filter stocks with your saved scanners; make them on the dashboard
```

On Windows, in PowerShell:

```powershell
cd D:\projects\algotrade
python -m venv .venv                                  # once
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"  # once
.\.venv\Scripts\python.exe -m algotrade login         # each trading day
.\.venv\Scripts\python.exe -m algotrade run           # leave this window open; stop with Ctrl+C
```

Then open http://127.0.0.1:8765. The computer must stay awake while positions are open. If `run` says the port is in use, close the other dashboard first.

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
| [docs/traffic-light.md](docs/traffic-light.md) | Traffic Light: rules and where they come from, open questions, settings |
| [docs/traffic-light-baseline.md](docs/traffic-light-baseline.md) | Its results on one year of Kite history |
| [docs/trend-pullback.md](docs/trend-pullback.md) | Trend Pullback: rules, states, settings, research variants |
| [docs/trend-pullback-results.md](docs/trend-pullback-results.md) | Its results on five years of Kite history |
| [docs/opportunity-scanner.md](docs/opportunity-scanner.md) | Archived: estimates which stocks move more than usual today; not better than simple baselines |
| [docs/scanners.md](docs/scanners.md) | Scanners that filter stocks, saving them, and running them as a pipeline |
| [research/README.md](research/README.md) | Tested ideas and their status |
| [docs/indicators.md](docs/indicators.md) | SMA, RSI, Wilder ADX/DI/ATR, VWAP, candle alignment, warm-up |
| [docs/lifecycle.md](docs/lifecycle.md) | Per-stock statuses, the 10-trade quota, approval, dashboard controls |
| [docs/risk.md](docs/risk.md) | Risk limits, broker-side protective stops, square-off, restart and failure handling |
| [docs/config.md](docs/config.md) | Every configuration key and its default |
| [docs/testing.md](docs/testing.md) | Test suite, replay method, reports, synthetic replay results |
| [docs/assumptions.md](docs/assumptions.md) | Interpretations, deviations and open questions |
| [docs/timeframes.md](docs/timeframes.md) | Trading profiles, choosing candles, history limits, overnight holding |
| [docs/market-sessions.md](docs/market-sessions.md) | Opening, mid and closing session: limiting entries, comparing them in a replay, results |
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
  strategies/traffic_light.py   the Traffic Light strategy
  strategies/trend_pullback/    the Trend Pullback strategy and its research report
  execution/    order engine (fills, protective SL, exits, P&L), paper broker, Kite broker, validation, charges
  risk/         limits, kill switch, persistence, square-off
  indicators.py SMA, Wilder DMI/ATR, session VWAP, indicator snapshots
  market_sessions.py  the sessions of the day and which of them a strategy may enter in
  session_report.py   comparison of the sessions in a replay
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