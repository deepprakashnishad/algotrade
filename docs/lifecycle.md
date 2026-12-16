# Per-stock lifecycle

Each stock on the watchlist has a persisted row in `data/strategy.sqlite` → `stocks`. The row is keyed by run mode, so paper and live progress are counted separately.

| Status | Meaning | Real entries |
|---|---|---|
| `NOT_STARTED` | Enabled, no completed real trade yet | yes |
| `TESTING` | At least one completed real trade, below the limit | yes |
| `REVIEW_PENDING` | Completed trades reached `trade_limit` (10). Waiting for your review. | **no** |
| `APPROVED` | You approved more trades. The limit went up by `approve_increment` (10). | yes, until the new limit |
| `DISABLED` | Turned off on the dashboard | no |

Rules:
- Quantity is 1 share by default. `max_test_quantity` (1) is a hard cap, so the dashboard refuses a higher quantity. Quantity is never raised automatically.
- A trade counts only once it has **completed**: it was filled and then closed. Rejected orders, unfilled entries and cancelled entries don't count.
- Reaching the limit switches the stock to `REVIEW_PENDING` immediately. Further real entries are blocked with the reason `REVIEW_PENDING`. You must explicitly press **Approve more** (dashboard) to continue.
- Counts, limits and statuses survive restarts.
- In **paper** mode, stocks marked `enabled = true` in the config watchlist start enabled. In **live** mode every stock starts disabled, whatever the config says, and must be enabled on the dashboard one at a time.
- Disabled stocks are still monitored, and the shadow variants still trade them virtually.
- Positions closed by startup recovery (an open position found after a restart) are handled by the risk engine. They are **not** added to the stock's completed count, because the strategy can't tie them to a setup. See [assumptions.md](assumptions.md).

## Watchlist

The default watchlist is the 20 stocks from the spec. In the example config, only RELIANCE, HDFCBANK and ICICIBANK are enabled for paper trading. At startup every symbol is checked against the Kite instrument master, and the app refuses to start on an unknown symbol.

Dashboard controls (POST, need the page's CSRF token):
- **Enable** / **Disable** a stock for real trades
- **Approve more** (only in `REVIEW_PENDING`)
- **Qty** (1 … `max_test_quantity`)
- **Add** / **Remove** a symbol. It must be an NSE equity in the instrument master. Adding warms the stock up from history and subscribes to its ticks. Added stocks start disabled. Removing is refused while a real position is open. Changes persist in `data/watchlist_changes.json`.

## Dashboard

`http://127.0.0.1:8765` (`dashboard_port`, 0 disables). It binds to localhost only. Pages:

- **Overall summary:** mode, feed state, risk state, today's real P&L and metrics with sample-size warnings.
- **Stock table:** status, completed/limit, quantity, trend/momentum state per timeframe, failed conditions, filter results, open position, controls.
- **Live setup monitor:** active setups with trigger, stop and distance from LTP.
- **Shadow comparison:** per variant trades, win rate, net R, expectancy, profit factor, drawdown and realized R:R. **Sample size is shown first** and samples under 30 are flagged.
- **Trade detail:** the full journal JSON for any trade.
- **Report downloads:** every CSV plus `summary.md`.
