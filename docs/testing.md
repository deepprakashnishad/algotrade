# Testing, replay and reports

## Automated tests

`pytest` runs about 325 offline tests in about a minute. No network or credentials are needed, and nothing ever reaches a real broker: every test uses the `PaperBroker` or a virtual book. `KiteBroker` refuses every order call unless live mode **and** the consent env var are both set, and a test checks that too.

| File | Covers |
|---|---|
| `test_mtf_rules.py` | each of the 8 mandatory conditions failing on its own, the ADX threshold being strict, indicators not ready, setup trigger/stop/expiry, bullish candles not being setups, the entry window, SMA proximity and the strong-ADX exception, live crossing, ignoring a crossing on a red trigger candle, duplicate crossings, low-breach invalidation, expiry, stale data, trend revalidation, the slippage guard, one position per stock, multiple stocks, stop tick rounding, stop exits, FIXED 3R/4R/5R, failed 3R extension, 4R lock → 5R, profit-lock stop, extension giving back to −1R, momentum lost, PROGRESSIVE breakeven/locks, EXTEND_PROTECT_1R, the stop never widening, invalid risk, square-off, charges and net R |
| `test_mtf_filters.py` | each filter A–J passing and failing independently, pivots never using the last k candles, the charges-vs-R check, filters failing closed on errors |
| `test_mtf_integration.py` | full paper path through the app: setup → live break → paper order → **broker SL placed at setup low − 1 tick** → stop → journal row → stock progress. Also: disabled stocks, rejected and unfilled entries not counting, the 10-trade quota → REVIEW_PENDING → approval, persistence across restart, data-gap invalidation, the dashboard refusing a POST without the CSRF token and binding to 127.0.0.1, shadow-variant isolation, CLOSE_CONFIRMATION and CONFIRM_AND_RETEST (fill and expiry), deterministic replay, **no look-ahead in replay** (trades closed before a cut-off are identical with and without later data), ambiguous bars, stop-and-target in one bar, report metrics (net win definition, breakeven, gross win rate), indicators vs TA-Lib, Wilder hand values and warm-up, the indicator series ignoring bad candles, out-of-order ticks being dropped |
| `test_replay_history.py` | intervals and request limits per profile, splitting long ranges, dropping unfinished candles, warm-up history, native and 1-minute-built candles giving identical trades, live-break entries on 5m bars, same-day square-off at the last price, swing holding overnight with delivery charges |
| `test_profiles.py` | strategies on roles instead of fixed candles, one strategy on several profiles and timeframes, choosing the candle in the config, refused combinations, live mode refusing overnight profiles, daily/weekly/monthly candles and history, journal migration |
| `test_entry_rules.py` | setups valid for several candles or trading days, the setup low ignored, restarts in between, parameters per profile, refused values |
| `test_overnight.py` | swing kept at square-off while intraday closes, kill switch closing both, nights, weekends and restarts, stops placed again at the open, gaps, pre-open prices ignored, the daily loss counting today only, delivery charges, the owner's own shares left alone, long-term entries on the next day, long-term replay without look-ahead |
| `test_strategy_replay.py` | any other strategy: fills at the next open, stops, targets, trailing, gaps, ambiguous bars, limit entries, shorts, ticks, square-off and overnight holding, signals not traded being counted, **no look-ahead**, Kite history, daily candles, paper trades in the journal, reports per strategy, the command line and the dashboard |
| `test_dashboard_api.py` | trade filters, sorting and paging, error format, token and Host checks, health, replay jobs (start, progress, cancel, crash, blocked in market hours, a real run on synthetic CSV data), run folders, one trade count per stock across profiles, performance, settings without secrets, the page and its assets, the offline dashboard |
| `test_protective_stop.py` | SL placement and acknowledgement, SL rejection → CRITICAL alert + emergency exit, unacknowledged SL → entries blocked + exit, stop tighten → broker trigger modified (never loosened), stop hit using the resting SL instead of a second order, restart adopting a position and reusing its SL, the `KiteBroker` live guard, the aggregate risk limit |
| `test_execution.py`, `test_safety.py`, `test_marketdata.py`, `test_units.py`, `test_kite_adapters.py` | the foundation: candles, gaps, staleness, disconnects, order validation, partial fills, rejections, duplicates, every risk limit, square-off success/failure, reconciliation, persistence |

`npm test` in `frontend/` covers the page: nothing is sent before a confirmation, the real-money wording in live mode, refusals staying visible, the quantity cap, a new token after a restart, the warnings for a lost connection or a stopped trading loop, and the synthetic, hypothetical and small-sample labels, and choosing a strategy and its candle.

## Replay

`python -m algotrade replay --from YYYY-MM-DD --to YYYY-MM-DD` downloads Kite history for the watchlist (both dates included). Each timeframe of the profile is fetched at its own interval, starting early enough to warm up the indicators; see [timeframes.md](timeframes.md). `--csv-dir DIR` reads 1-minute `<SYMBOL>.csv` files instead, with columns `date,open,high,low,close,volume`; add `--synthetic` if the data is made up. `--variants V1,V2` limits the shadow variants. The replay uses the **same** `VariantRunner` code as live trading.

`--strategy NAME` replays another strategy from the config. `--profile` defaults to the strategy's first profile. The rules below are those of MTF_ADX_PULLBACK; [adding-a-strategy.md](adding-a-strategy.md) has the ones for every other strategy.

Each run gets its own folder, `data/replay/<date-time>-<profile>` (or `--out`), with the reports, `replay.sqlite` and `run.json` (settings, data label, status, progress).

Rules that keep it honest:
- Bars are processed in time order. Higher-timeframe candles become visible only once they have completed, and a bar is evaluated knowing only what was complete at its start.
- Intrabar order is never invented. If a bar both breaches the setup low and crosses the trigger, the setup is discarded (`AMBIGUOUS_BAR`). If a bar reaches both the stop and the target, the **stop** is assumed and the trade is flagged `ambiguous`. A crossing counts only if the previous close was at or below the trigger. Entries fill at the trigger, or at the bar open if it gapped through.
- Scalping and intraday are squared off at the last bar boundary at or before `square_off`. Swing and long-term hold overnight. Trades still open when the data ends are closed at the last price as `END_OF_DATA`.
- Costs: full Zerodha charges (delivery charges for trades held overnight) plus `virtual_slippage_ticks` on entry and exit.
- Warm-up: no trades until the indicator minimums are met.
- In-sample / out-of-sample: the last `--oos` fraction of trading days (default 30%) is tagged `OUT_OF_SAMPLE`, and separate `by_variant_*.csv` files are written.
- Filter J needs bid/ask and depth, which minute history doesn't have, so **V9 (J) never trades in replay**. Filter H uses bar volume.

## Reports

`python -m algotrade report` (live/paper journal) and every replay write:
- `trades.csv`
- `by_strategy.csv`, `by_stock.csv`, `by_variant.csv`, `by_entry_mode.csv`, `by_exit_mode.csv`, `by_time_window.csv`, `market_conditions.csv`, `filter_effectiveness.csv` (baseline trades with each filter would-pass vs would-fail; only for a strategy with filters)
- `summary.md`. For a replay it also counts the steps from signals to trades: why setups weren't traded and, for MTF_ADX_PULLBACK, how often each trend rule passed. The same counts are in `run.json` and on the Replay page.

Every variant trades the same setups, and a paper trade has a SHADOW copy. So that no trade is counted twice, REAL, SHADOW and REPLAY are separate groups, and only `trades.csv`, `by_variant*.csv`, `by_entry_mode.csv` and `by_exit_mode.csv` go beyond V0. A report without trades has only its column headers.

Metrics: trades, wins/losses/breakeven, net win rate, gross win rate, gross/net P&L, charges, total and average R, average win/loss R, **realized R:R** (average win R / average loss R, not the target), profit factor, expectancy (net and gross R, ₹), max drawdown (R and ₹), max consecutive losses, duration, MFE/MAE with quartiles, cost impact, % of trades reaching 1R … 5R, and the ambiguous count. Any group under 30 trades is flagged as a small sample.

## Results so far: synthetic data only

No real market data or Kite credentials were available while this was built. The replay was run on **synthetic random-walk** 1-minute data: 5 made-up symbols priced ₹450–₹3,200, 60 trading days. A random walk has no exploitable trend structure by construction, so these numbers say **nothing** about whether the strategy works. They show that the pipeline runs end to end and how costs behave.

| | Value |
|---|---|
| Bearish 2m candles in the entry window after warm-up | 21,980 |
| ... passing all 8 mandatory conditions | 238 (1.1%) |
| Most common failure | `2m_plus_di_rising` (fails on 91% of bearish candles) |
| V0 baseline trades (5 symbols × 60 days) | 26 |
| V0 gross win rate / net win rate | 61.5% / 34.6% |
| V0 expectancy, gross / net | +1.57 R / −1.17 R |
| Average initial risk (1 share) | ₹0.70 |
| Average round-trip charges (1 share) | ₹1.84 = **2.74 R** |
| In-sample / out-of-sample V0 trades | 20 / 6 |
| Replay run time | ~7 s |

Two structural findings carry over to real data:

1. **The setup is rare.** The setup candle must be bearish, yet 2m +DI must rise on that same candle. A red candle usually lowers +DI, so most bearish candles fail. Expect few trades per stock per day.
2. **At 1 share, charges are larger than the risk.** The stop is one tick below a single 2-minute candle, so risk per share is often under ₹1–3. Round-trip charges on one share of a ₹1,000–₹3,000 stock are about ₹1.5–2, mostly STT, stamp duty, exchange fees and the 0.03% brokerage. Net results in R will look much worse than gross results until quantity grows. The reports show gross and net side by side so the edge itself can be judged separately from cost drag.

Real evaluation needs a replay on Kite history (`--from/--to`) and then paper trading.
