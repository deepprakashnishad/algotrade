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
- Reaching the limit switches the stock to `REVIEW_PENDING` immediately. Further real entries are blocked with the reason `REVIEW_PENDING`. You must explicitly press **Allow more trades** (dashboard, Live page) to continue.
- Counts, limits and statuses survive restarts. With several profiles they are shared: the limit is per stock, not per profile.
- In **paper** mode, stocks marked `enabled = true` in the config watchlist start enabled. In **live** mode every stock starts disabled, whatever the config says, and must be enabled on the dashboard one at a time.
- Disabled stocks are still monitored, and the shadow variants still trade them virtually.
- Swing and long-term positions are resumed after a restart and count when they close.
- Positions closed by startup recovery (an open position found after a restart) are handled by the risk engine. They are **not** added to the stock's completed count, because the strategy can't tie them to a setup. See [assumptions.md](assumptions.md).

## Watchlist

The default watchlist is the 20 stocks from the spec. In the example config, only RELIANCE, HDFCBANK and ICICIBANK are enabled for paper trading. At startup every symbol is checked against the Kite instrument master, and the app refuses to start on an unknown symbol.

Controls on the dashboard's Live page. Click a stock to open them. Each one asks for confirmation, and in live mode says that real money is used:
- **Turn on** / **Turn off** trading for a stock. Turning it off stops new trades; an open position keeps its stop.
- **Allow more trades** (only in `REVIEW_PENDING`)
- **Shares per trade** (1 … `max_test_quantity`)
- **Add** / **Remove** a symbol. It must be an NSE equity in the instrument master. Adding warms the stock up from history and subscribes to its ticks. Added stocks start disabled. Removing is refused while a real position is open. Changes persist in `data/watchlist_changes.json`.

## Dashboard

`http://127.0.0.1:8765` (`dashboard_port`, 0 disables). It binds to localhost only. `python -m algotrade dashboard` opens it without trading. The page must be built once (see the README). The JSON API behind it is described in [api.md](api.md).

The header on every page shows paper or live, the price feed, whether new trades are allowed, and the time left until intraday positions are squared off. A red banner replaces it when the app stops answering or the trading loop hasn't reported for 10 seconds.

- **Overview:** today's P&L, open positions, setups being watched, all results so far, latest trades and alerts.
- **Live:** every stock per profile, with its conditions, prices, optional filters and controls.
- **Trades:** paper, live and shadow trades, or one replay's. Click a stock for everything recorded about the trade.
- **Performance:** metrics, running total, drawdown, spread of results, variants compared, results by stock, time and exit reason, and the report downloads.
- **Replay:** start, watch and cancel replays, and compare variants on all, in-sample and out-of-sample days.
- **Alerts:** the last 50 since the app started.
- **Settings:** the configuration in use, read-only.

Fewer than 30 trades always shows a warning. Replay and shadow results are marked hypothetical, and replays show where their data came from.
