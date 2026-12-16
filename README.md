# AlgoTrade

The foundation for a personal intraday and scalping algo trading app for Indian markets on Zerodha (Kite Connect). It's built for one person: one process, Python, the official `kiteconnect` library and SQLite. There's no HFT and no heavy infrastructure.

**No trading strategy is included.** The app gives you a pluggable strategy interface, and the entry and exit rules plug in later.

**Paper trading is the default.** In paper mode the app uses live Kite market data and simulates the fills. Live order placement needs two things: `mode = "live"` in the config **and** `ALGOTRADE_ALLOW_LIVE=I_ACCEPT_REAL_MONEY_RISK` in the environment.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                                   # 60 tests, no network needed

cp config.example.toml config.toml
export KITE_API_KEY=... KITE_API_SECRET=...
python -m algotrade login                # daily: saves the access token to data/
python -m algotrade run                  # paper mode by default
python -m algotrade status               # today's persisted risk state and trade journal
```

Optional Telegram alerts: set `ALGOTRADE_TELEGRAM_TOKEN` and `ALGOTRADE_TELEGRAM_CHAT_ID`.

## Layout

```
algotrade/
  marketdata/   candles.py (tick→candle, forming vs completed, gaps), store.py (in-memory),
                health.py (disconnect/stale), kite_feed.py (WebSocket + historical warm-up)
  strategy/     base.py (Strategy, Signal, StrategyContext), stops.py (fixed/trailing/structure,
                targets, R:R), options.py (underlying signal → option contract), engine.py
  execution/    engine.py (orders, fills, exits, P&L), paper.py, kite_broker.py,
                validation.py (exchange/broker rules, rate limits), charges.py
  risk/         manager.py (limits, kill switch), store.py (SQLite), squareoff.py
  app.py        single-threaded event loop and wiring
strategies/template.py   empty strategy skeleton to copy
```

## How the requirements map to the code

**Market data**
- Ticks from the WebSocket are aggregated into 1, 2, 3, 5, 15 and 30-minute candles, all at the same time for each instrument. Buckets are anchored at 09:15, the same way Kite aligns them.
- Strategies only receive completed candles. `ctx.forming()` shows the candle that is still forming. A candle completes on the first tick of the next period or by the clock, so quiet instruments still close their bars on time.
- History is preloaded for indicator warm-up. Kite has no 2-minute interval, so 2-minute history is resampled from 1-minute candles. The partial candle that Kite returns for the current period is dropped.
- Missing candles are detected, both within the live session and between preloaded history and the live feed. Disconnects and stale instruments are also detected. Any of these blocks new entries and raises an alert.

**Strategy engine**
- `on_candle` and `on_tick` hooks, and signals can be bullish or bearish.
- Signals can trade the equity itself (`EquityExecution`; a bearish signal is an MIS short) or an option on the underlying (`OptionExecution`: bullish buys a CE, bearish buys a PE, with ATM, ITM or OTM steps and a choice of expiry).
- Each strategy gets trading windows, and the global first and last entry times still apply on top.
- Stops can be `FixedStop`, `TrailingStop` or `StructureStop`. Targets can be a price, points, a percent or an `rr` multiple. A stop can be measured on the underlying or on the traded instrument (for example, the option premium). Strategies can tighten a stop but never loosen it.
- Strategies never see the broker. A strategy that keeps raising errors is disabled, and its open positions are still managed.

**Execution**
- The signal-to-order path does no disk I/O. Journaling and risk-state writes go to a background SQLite writer.
- Fills and average prices come from broker order updates: the WebSocket push, with order polling as a fallback.
- Partial fills become positions of the size that actually filled, and the unfilled remainder is cancelled after `entry_timeout_s`.
- Rejected orders release the position slot and raise an alert. A duplicate signal (same strategy, instrument, direction and bar) is dropped.
- Latency is recorded for trigger→signal, signal→order acknowledgement and order→fill (p50, p95 and max).
- Slippage is recorded against the LTP at signal time. P&L is booked net of Zerodha charges (brokerage, STT, exchange fees, SEBI fees, stamp duty, GST), using rates from zerodha.com/charges as of Dec 2026. The rates are configurable.
- Orders are checked against lot size, tick size, freeze quantity, MIS-only, the index-not-tradable rule, the max order value, Zerodha's block on stock-option market orders, the market-protection requirement on MARKET orders, and the order rate limits (8/s by default, under Kite's 10/s, 400/min and 5,000/day).
- Exits use marketable limit orders that get re-priced more aggressively until they fill. After `exit_max_attempts` they fall back to a MARKET order with protection, and CRITICAL alerts go out.

**Intraday safety**
- Square-off runs at `session.square_off` (15:10 by default). Config validation refuses any time later than 5 minutes before Zerodha's own auto square-off (15:25 for equity, 15:26 for F&O).
- Square-off is confirmed from the **broker's** positions. The app's own bookkeeping isn't treated as proof. If MIS positions aren't flat within `square_off_confirm_timeout_s`, CRITICAL "SQUARE-OFF FAILED" alerts repeat every 60 seconds and exits keep being retried until they are. Monitoring continues after confirmation, so a late fill can't slip through.
- Configurable limits: last entry time, max trades per day, max daily loss (realized plus open MTM, net of charges), max simultaneous positions, and a cooldown after each entry or exit.
- Averaging is always disabled, and no setting turns it back on. Only one live position is allowed per underlying and per traded instrument.
- Breaching the daily loss limit trips a kill switch. It flattens everything and stops entries for the rest of the day.
- Risk state persists across restarts in `data/risk.sqlite`: trades, P&L, cooldown timestamps and the kill switch. Today's limits are locked on first start, so a restart with a looser config can't loosen them. On startup the counters are also reconciled against the broker, and the more conservative number wins.

## Decisions you should know about

- **Stops are managed by the app, not placed at the broker.** Stop and target levels are watched on live ticks, and the app exits with marketable limit orders. If the app stops mid-trade, there is no stop sitting at the broker. To limit the damage:
  - a CRITICAL alert fires when the app stops with open positions,
  - on restart, any open MIS position is adopted and exited immediately, because its stop levels are unknown,
  - Zerodha's own 15:25 square-off still applies as a last resort.

  A broker-side protective SL order can be added later if you want it.
- **Square-off and reconciliation act on every MIS position in the account**, including manual ones. Use a separate account, or don't hold manual MIS positions while the app runs.
- **Option execution only buys options** (CE for bullish, PE for bearish). Option selling isn't supported.
- **Orders above the freeze quantity are rejected**, not sliced.
- **Live trading needs your static IP registered** on the Kite developer console. This is part of SEBI's retail algo rules, in force from April 2026. A Kite Connect subscription is needed for the WebSocket and historical data.

## Testing

`pytest` runs 60 offline tests covering:
- candle building
- gaps and staleness
- stops and targets
- option selection
- charges
- order validation
- entry, exit, partial fills, rejections and duplicates
- every risk limit
- square-off success and failure
- broker reconciliation
- persistence across restarts

The paper broker has failure-injection switches (`fills_enabled`, `reject_next`, `fail_positions`) for drills.
