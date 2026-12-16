# Configuration reference

`config.toml` (copy `config.example.toml`). All times are IST, `"HH:MM"`. Unknown strategy parameters are rejected at startup.
The CLI loads `.env` from the directory containing the selected config file before reading configuration. Put credentials there as `KITE_API_KEY=...` and `KITE_API_SECRET=...`; the existing process environment takes precedence. Keep `kite_api_key_env` set to the variable name `KITE_API_KEY`, not the API key value.

## Top level

| Key | Default | Meaning |
|---|---|---|
| `mode` | `"paper"` | `paper` or `live`. Live also needs `ALGOTRADE_ALLOW_LIVE=I_ACCEPT_REAL_MONEY_RISK`. |
| `data_dir` | `./data` | SQLite files, access token, reports |
| `kite_api_key_env` | `KITE_API_KEY` | env var holding the API key |
| `kite_access_token_file` | `./data/access_token.txt` | written by `login` |
| `warmup_days` | 5 | history preloaded at startup |
| `candle_history` | 500 | completed candles kept in memory per stock and timeframe |
| `dashboard_port` | 8765 | 0 disables. Always bound to 127.0.0.1. |

## `[session]`

| Key | Default | |
|---|---|---|
| `market_open` / `market_close` | 09:15 / 15:30 | |
| `first_entry` | 09:20 (example: 09:30) | global, on top of the strategy's own window |
| `last_entry` | 14:45 | |
| `square_off` | 15:10 | must be ≤ 15:20 (5 min before Zerodha's 15:25) |
| `square_off_confirm_timeout_s` | 120 | |
| `holidays` | `[]` | `"YYYY-MM-DD"` list. The app won't run on these or on weekends. |

## `[risk]`

See [risk.md](risk.md). Built-in defaults: `max_trades_per_day` 5, `max_daily_loss` 2000, `max_open_positions` 1, `cooldown_seconds` 300, `square_off_on_daily_loss` true, `max_order_value` 200000, `stale_tick_seconds` 10, `max_total_exposure` 500000, `max_aggregate_risk` 5000. The example config sets values suited to 1-share multi-stock testing (20 / 500 / 5 / 60 / … / 50000 / 200).

## `[execution]`

| Key | Default | |
|---|---|---|
| `entry_order_type` | LIMIT | marketable limit. MARKET sends `market_protection_pct`. |
| `entry_limit_buffer_ticks` | 2 | how far through the LTP the entry limit goes (capped by the strategy's max price) |
| `entry_timeout_s` | 10 | unfilled remainder cancelled after this |
| `exit_limit_buffer_ticks` | 5 | |
| `exit_retry_s` / `exit_max_attempts` | 5 / 5 | exit re-pricing |
| `market_protection_pct` | 2.0 | |
| `max_orders_per_second/minute/day` | 8 / 300 / 3000 | under Kite's 10 / 400 / 5000 |
| `reconcile_interval_s` / `order_poll_interval_s` | 15 / 2 | |
| `protective_stop` | true | broker-side SL for every position |
| `protective_sl_limit_ticks` | 20 | |
| `protective_verify_s` | 5 | |
| `stop_trigger_grace_s` | 3 | |
| `ack_timeout_s` | 5 | unacknowledged orders older than this block entries |

## `[paper]`

`slippage_ticks` 1 and `partial_fill_ratio` 1.0.

## `[charges]`

Zerodha rates as of December 2026: equity intraday brokerage 0.03% capped at ₹20, STT 0.025% on the sell side, NSE transaction charge 0.00307%, SEBI fee ₹10/crore, stamp duty 0.003% on the buy side, GST 18% on (brokerage + SEBI fee + transaction charge). Check these against zerodha.com/charges from time to time.

## `[[strategies]]` (MTF_ADX_PULLBACK)

```toml
[[strategies]]
name = "mtf_adx_pullback"
class = "algotrade.strategies.mtf_adx:MtfAdxPullbackStrategy"
[strategies.params]
...
```

### Strategy parameters (`strategies.params`)

| Key | Default | |
|---|---|---|
| `adx_min_2m` | 20.0 | |
| `proximity_max_atr` | 0.5 | |
| `strong_trend_adx_15m` | 30.0 | |
| `stop_buffer_ticks` | 1 | |
| `max_entry_slippage_ticks` | 10 | |
| `max_entry_slippage_r` | 0.3 | |
| `retest_expiry_s` | 240 | |
| `first_entry` / `last_entry` | 09:30 / 14:45 | |
| `virtual_slippage_ticks` | 1 | shadow fills |
| `default_quantity` | 1 | |
| `max_test_quantity` | 1 | hard cap |
| `trade_limit` | 10 | |
| `approve_increment` | 10 | |
| `max_rejection_log_per_day` | 2000 | |
| `shadow_enabled` | true | |
| `db_path` | `<data_dir>/strategy.sqlite` | |
| `watchlist` | — | `[{symbol = "NSE:X", enabled = true, quantity = 1}]` |
| `shadow_variants` | defaults | `[{id, description, filters = [..], entry_mode, exit_mode}]` |

### `strategies.params.indicators`

`sma_fast` 20, `sma_slow` 200, `dmi_period` 14, `volume_period` 20, `min_candles_2m` 250, `min_candles_5m` 100, `min_candles_15m` 60.

### `strategies.params.filters`

| Key | Default |
|---|---|
| `c_min_range_atr` / `c_max_range_atr` | 0.5 / 1.5 |
| `c_min_stop_atr` / `c_max_stop_atr` | 0.0 / 3.0 |
| `c_min_stop_ticks` / `c_max_stop_ticks` | 2 / 100000 |
| `d_base_max_distance_atr` | 0.5 |
| `d_strong_rising_max_distance_atr` | 1.0 |
| `d_strong_adx` | 30.0 |
| `d_max_entry_sma_distance_atr` | 1.5 |
| `f_min_separation_atr` | 0.5 |
| `g_min_reward_r` | 3.0 |
| `g_pivot_strength` / `g_pivot_lookback` | 2 / 150 |
| `g_opening_range_minutes` | 15 |
| `h_setup_max_ratio` / `h_trigger_min_ratio` / `h_min_elapsed_s` | 1.5 / 1.0 / 20 |
| `i_pivot_strength` / `i_lookback` | 2 / 150 |
| `j_max_spread_pct` / `j_max_spread_ticks` | 0.05 / 3 |
| `j_min_depth_multiple` / `j_min_avg_volume` | 10 / 5000 |
| `j_max_slippage_r` / `j_max_charges_r` | 0.1 / 0.5 |

## Environment variables

| Var | Use |
|---|---|
| `KITE_API_KEY`, `KITE_API_SECRET` | Kite Connect app credentials (the secret is only needed for `login`) |
| `ALGOTRADE_ALLOW_LIVE` | must equal `I_ACCEPT_REAL_MONEY_RISK` for live orders |
| `ALGOTRADE_TELEGRAM_TOKEN`, `ALGOTRADE_TELEGRAM_CHAT_ID` | optional alerts |
