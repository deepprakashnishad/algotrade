# Dashboard API

Served at `http://127.0.0.1:8765` (`dashboard_port`) by `python -m algotrade run`, or by `python -m algotrade dashboard`, which has no feed, broker or orders. In the second case `trading` is `false`, `/api/state` has only the stored results, and stock and watchlist commands are refused. Internal to this app: it may change with the UI. Code: `algotrade/dashboard.py` and `algotrade/replay_runs.py`.

`GET /` and `GET /assets/{name}` serve the built page from `algotrade/web` (see `frontend/README.md`). Every response has a content security policy that allows only this server's own files.

## Access

- It binds to 127.0.0.1. Requests whose `Host` isn't `localhost`, `127.0.0.1` or `[::1]` (any port) get 403.
- Every POST needs the header `X-AlgoTrade-Token`. Read the token from `GET /api/session`. It changes every time the app starts.
- No CORS headers are sent, so pages from other origins can't read responses. A frontend dev server must proxy `/api` and `/reports`.

## Errors

Every error is `{"error": "<message>", "code": "<CODE>"}`.

| Status | Code | Meaning |
|---|---|---|
| 400 | `BAD_REQUEST` | invalid parameter or body, or a command the strategy refused |
| 403 | `FORBIDDEN` | wrong token or host |
| 404 | `NOT_FOUND` | no such path, trade, report or run |
| 409 | `CONFLICT` | valid, but not possible right now |
| 409 | `NOT_READY` | the replay has no results yet |
| 413 | `TOO_LARGE` | body over 64 KB |
| 500 | `INTERNAL_ERROR` | unexpected; see the log |
| 503 | `DATABASE_UNAVAILABLE` | the journal can't be read |
| 503 | `STORE_UNAVAILABLE` | `data/scanners.json` can't be read; it is left as it is |
| 504 | `TIMEOUT` | the trading loop didn't answer; the command may still run |

## Reading

| Request | Returns |
|---|---|
| `GET /api/health` | `status` (`ok` or `degraded`), `mode`, `trading`, `database {ready, trades}`, `event_loop {ready, snapshot_age_s}`, `running_replay`. Status 503 if the database isn't ready. |
| `GET /api/session` | `token`, `mode`, `trading`, `strategies` (one per profile, named `<strategy>:<profile>`), `replay_jobs_available` |
| `GET /api/state` | live snapshot: feed, `square_off` phase and `square_off_at`, kill switch, `positions` of every strategy (entry, last price, stop, target, `pnl` since entry after estimated charges), per-strategy stocks and setups (MTF_ADX_PULLBACK) or `watched` stocks with their latest candle per role (every other strategy), alerts (each with its time, `at`), plus `summary_real` and `stock_metrics` |
| `GET /api/config` | the settings in use, for display: limits, session, strategy, profiles (each with its `entry_rules` and `changes`, its own values), variants, watchlist, and `strategies`: for each its `name`, journal `id`, `version`, `symbols`, `profiles`, `has_variants`, `replay_only`, `allowed_sessions` (per profile, `null` for any time) and `choices` (the candles it can run on, per profile). `market_sessions` has `enabled` and the `sessions` with `start` and `end`. `entry_rules` and `variants` describe MTF_ADX_PULLBACK and are empty without it. Never credentials or file paths. |
| `GET /api/performance` | metrics, running total and breakdowns (below) |
| `GET /api/shadow` | metrics per `REAL:`/`SHADOW:` variant, with the strategy in between if there are several |
| `GET /api/trades` | one page of trades (below) |
| `GET /api/trades/{id}` | one trade with its full `details`, and `setup` if the strategy recorded one to draw. `/api/trade/{id}` also works. |
| `GET /api/setups` | recorded setups, traded or not (below) |
| `GET /api/opportunity` | the archived Opportunity Scanner: `status` (`idle`, `running`, `done`, `failed`), `progress`, `error`, `available` (newest decision time today), `lists` of stocks, and `result` with the readings per decision time, or `null`. Moves are fractions of the price without a direction. |
| `GET /api/scanners` | `kinds` with their settings, saved `scanners` (each with its `rule` in words, and `problem` if it can't be used) and `pipelines`, `lists` of stocks, and the last run: `status`, `progress`, `error`, `result`. A step of kind `liquidity` also has `warnings` and `records`: per stock the values, `passed`, `reasons` (`code`, `text`) and `data`, the availability of price, history, F&O list and quote. Traded value is in rupees |
| `GET /api/reports` | available report files |
| `GET /reports/{filename}` | download a report; accepts `mode` and `run` |
| `GET /api/replays` | all replay runs, newest first |
| `GET /api/replays/{id}` | one run plus `by_variant` metrics for `ALL`, `IN_SAMPLE` and `OUT_OF_SAMPLE`, and `session_comparison` (the run's `sessions.json`, or `null`) |

### `GET /api/trades`

| Parameter | Default | |
|---|---|---|
| `mode` | all | `REAL`, `SHADOW`, `REPLAY` |
| `run_mode` | all | `paper`, `live`, `replay` |
| `strategy` | all | the journal's `strategy_id` |
| `symbol`, `variant`, `profile`, `exit_reason` | all | exact match |
| `date_from`, `date_to` | all | trading date, `YYYY-MM-DD`, both included |
| `sort` | `exit_ts` | any trade column except `details`; missing values come last |
| `order` | `desc` | `asc` or `desc` |
| `limit`, `offset` | 300, 0 | `limit` is at most 1000 |
| `run` | live journal | a replay id: read that run's trades instead |

Returns `{items, total, limit, offset, sort, order}`. `total` counts every match. `REAL` means an execution through the broker interface, which is the paper broker when `run_mode` is `paper`.

### `GET /api/setups`

Setups with candles to draw; only Traffic Light records them. Parameters: `run` (default: the live journal), `strategy` (the instance, such as `traffic_light:intraday`), `symbol`, `outcome`, `limit` (50, at most 200), `offset`. Newest first.

Returns `{items, total, limit, offset, counts}`. `counts` gives the number per outcome and reasons. An item's `details` has the pair, range, `candles`, `events` and `trade` (empty if there was none).

### `GET /api/performance`

Takes the same filters as `/api/trades` (no sorting or paging). `variant` defaults to `V0`.

Returns `variant`, `metrics`, `curve` (one point per closed trade: `net_r`, `total_r`, `drawdown_r`), `by_symbol`, `by_exit_reason`, `by_time`, `by_session` (session of the entry), `by_month`, `by_direction` and `by_strategy` for that one variant, and `by_variant` for all of them (empty when the trades come from several strategies). Variants are alternative versions of the same setups, so they are never added up.

### Replay runs

| Field | |
|---|---|
| `status` | `queued`, `running`, `completed`, `failed` (see `error`), `cancelled`, `interrupted` (stopped reporting for 5 minutes), `unknown` (a folder from before runs were recorded) |
| `progress` | `{phase, done, total}`; `download` counts symbols, `replay` counts days |
| `data_label` | `REAL` (Kite history), `SYNTHETIC`, `CSV_UNVERIFIED`, `UNKNOWN`. Always show it next to results. |
| `hypothetical` | always `true` |
| `profile`, `timeframes`, `variants`, `symbols`, `oos`, `out_of_sample_from`, `square_off` (`null` for overnight profiles), `overnight`, `entry_rules`, `virtual_slippage_ticks`, `strategy_version` | settings used |
| `strategy`, `strategy_id` | which strategy ran |
| `allowed_sessions` | the market sessions entries were limited to, or `null` |
| `signals`, `signal_trades`, `not_traded` | signals given, the trades they became, and how many weren't traded by reason. For MTF_ADX_PULLBACK these cover V0, and a signal is a candle that passed all trend rules. `trades` counts every variant. |
| `candles_checked`, `rule_passes` | MTF_ADX_PULLBACK only: red candles in entry hours, and how many of them passed each trend rule |
| `index_points` | `true` if the run followed an index in points, without charges |
| `data_quality` | per symbol, how complete the downloaded candles were |
| `results_available`, `summary_available`, `report_files` | what can be read |

## Commands

| Request | Body |
|---|---|
| `POST /api/stock/{token}/enable`, `disable`, `approve` | `{}` |
| `POST /api/stock/{token}/set_quantity` | `{"quantity": 1}`, capped by `max_test_quantity` |
| `POST /api/watchlist/add`, `remove` | `{"symbol": "NSE:XYZ"}` |
| `POST /api/replay` | below; returns 202 and the new run |
| `POST /api/replays/{id}/cancel` | `{}` |
| `POST /api/opportunity` | `{"symbols": ["RELIANCE"], "date": "2026-12-16"}`, both optional; without `symbols` all F&O stocks. Returns 202 and the state. Only reads prices. 409 while a scan or a replay is running. |
| `POST /api/scanners/save` | `{"name": "Liquid", "kind": "turnover", "params": {"min": 200, "days": 20}}`; with `id` it changes that one. Returns the state and `saved`. |
| `POST /api/pipelines/save` | `{"name": "Morning", "universe": "fno", "steps": ["<scanner id>"]}`; `universe` is `fno`, `watchlist`, `studied` or `own` (with `symbols`). `id` as above. |
| `POST /api/scanners/delete`, `POST /api/pipelines/delete` | `{"id": "..."}`. A scanner used in a pipeline is refused. |
| `POST /api/pipelines/run` | `{"id": "..."}`, or `universe` and `steps` without saving; optional `date` (YYYY-MM-DD) and `time` (HH:MM, 09:15 to 15:30, not in the future): the day as it was at that time. Returns 202 and the state. 409 as for a scan. |

Stock and watchlist commands run on the trading event loop. With several profiles, status, quantity and trade count are shared per stock, so one command applies to all of them.

### `POST /api/replay`

```json
{"source": "kite", "from": "2026-12-01", "to": "2026-12-15", "profile": "scalping", "variants": ["V0", "V1"], "oos": 0.3}
{"source": "csv", "csv_dir": "D:/data/minutes", "synthetic": true, "strategy": "breakout", "profile": "intraday", "timeframe": "15m"}
```

`source` defaults to `kite`, `strategy` to the first one in the config, `profile` to that strategy's first profile, `oos` to 0.3 and `variants` to all. V0 always runs. `timeframe` is needed only if the strategy has several in the config. `variants` other than V0 exist only for MTF_ADX_PULLBACK. `"compare_sessions": true` also replays each [market session](market-sessions.md) on its own.

The job is `python -m algotrade replay` in a separate low-priority process, so it can't slow the trading loop and has no way to place orders. One runs at a time. Kite downloads are refused during market hours, because they share the rate limit that live gap recovery needs. A running job is cancelled when the app stops.
