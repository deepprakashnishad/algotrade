# Risk, execution and failure handling

## Hard rules

- **Paper by default.** Live orders need `mode = "live"` **and** `ALGOTRADE_ALLOW_LIVE=I_ACCEPT_REAL_MONEY_RISK`. `KiteBroker` checks both on every order call, modify and cancel.
- Scalping and intraday use MIS and are never held overnight. Swing and long-term use CNC and may be, in paper mode only: live mode refuses to start with them. See [timeframes.md](timeframes.md).
- No averaging, no pyramiding, one position per stock and per traded instrument.
- Square-off of every MIS position at 15:10 (`session.square_off`). It is confirmed against the **broker's** positions. If it can't be confirmed, CRITICAL alerts repeat. Config validation refuses any square-off later than 15:20, because Zerodha's own auto square-off for equity is 15:25 and charges ₹50 + GST.
- No new entries in an uncertain state: feed disconnected, stale or missing data, an order not acknowledged, a broker/app position mismatch, or the kill switch active.

## Limits (`[risk]`)

| Limit | Default in example | Scope |
|---|---|---|
| `max_trades_per_day` | 20 | all stocks |
| `max_daily_loss` | ₹500 | realized + open MTM, net of charges. Breach → kill switch, flatten everything including overnight positions, no entries for the day. An overnight position counts with today's change only. |
| `max_open_positions` | 5 | simultaneous |
| `max_total_exposure` | ₹50,000 | sum of open position values plus the new one |
| `max_aggregate_risk` | ₹200 | sum of (entry − stop) × qty plus the new one |
| `cooldown_seconds` | 60 | since the last entry or exit, all stocks |
| `max_order_value` | ₹200,000 | per order |
| per stock | 10 completed trades | see [lifecycle.md](lifecycle.md) |

Today's counters, realized P&L, the kill switch and the limits themselves are persisted in `data/risk.sqlite`. A restart can only make today's limits **stricter**, never looser.

## Broker-side protective stop

Every real position gets a resting **SL order** at the broker as soon as its entry fills. Its trigger is the strategy stop, rounded toward the position. Its limit is 20 ticks beyond the trigger (`protective_sl_limit_ticks`). Because it lives at Zerodha, it stays active if the app or the machine crashes.

- **Verification:** the broker must acknowledge the SL within `protective_verify_s` (5 s). If it doesn't, the app polls the order once. If the SL is still unconfirmed: entries are blocked ("uncertain order state"), a CRITICAL alert fires, and the position is exited.
- **Rejection or placement error:** CRITICAL alert and immediate emergency exit (`PROTECTIVE_STOP_FAILED`). There is no blind retry.
- **Partial entry fills:** the SL quantity follows the filled quantity.
- **Stop moves** (breakeven or profit locks) modify the SL trigger at the broker. A stop is never loosened.
- **Exits never create a second sell order.** For a target, momentum exit, square-off or kill switch, the resting SL is **modified** into a marketable limit. If it doesn't fill, it is re-priced more aggressively every `exit_retry_s`. After `exit_max_attempts`, a last-resort price bounded by `market_protection_pct` is used, with CRITICAL alerts. If a modify is refused, the order is cancelled, and a new exit is placed only after the broker confirms the cancel.
- **Stop trades through:** the SL is given `stop_trigger_grace_s` (3 s) to fill at the broker. After that it is converted to a marketable limit, so a fast gap can't leave it untriggered behind the market.

## Restart and reconnect

- **On startup:** today's risk state is loaded. Open MIS positions at the broker are adopted and exited (`STARTUP_RECOVERY`). An existing SL order with a matching symbol and side is **reused** as the exit order, never duplicated. Leftover app-tagged (`AT…`) entry orders are cancelled.
- **Overnight positions** (paper) are resumed, not exited: the stop, target and trade state are restored and the stop order is placed again with the first price of the day. If the broker no longer has the shares, a CRITICAL alert says so and the position is dropped. CNC shares the app didn't buy are never touched.
- **WebSocket disconnect:** entries stop at once and an alert is sent. Missed candles are backfilled from Kite history after reconnecting. Setups active during the gap are invalidated (`DATA_GAP`). Open positions remain protected by their broker SLs.
- **Out-of-order ticks** (exchange time older than the last one seen) are dropped and counted. Stale instruments block entries for that stock.
- **Reconciliation** runs every `reconcile_interval_s`. Unknown broker exposure blocks entries. Repeated mismatches raise CRITICAL alerts.
- **Ctrl-C with open positions:** a CRITICAL alert says the broker SLs are still active.

## Credentials

The Kite API key comes from the `KITE_API_KEY` env var, and the secret is used only by `login`. The daily access token goes to `data/access_token.txt`. `data/`, `config.toml`, `.env` and `*.sqlite` are git-ignored. Nothing secret is logged or shown on the dashboard.

## SEBI retail algo rules (in force from April 2026)

Live API order placement needs a **static IP registered** in the Kite developer console. MARKET and SL-M orders need non-zero market protection, which the app always sets. This strategy uses LIMIT and SL (stop-limit) orders. Zerodha's API rate limits (10 orders/s, 400/min, 5,000/day) are respected with headroom.
