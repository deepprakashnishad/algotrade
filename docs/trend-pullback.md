# Trend Pullback

ID `trend-pullback-v1`, class `algotrade.strategies.trend_pullback:TrendPullbackStrategy`, version 1.0. It waits for a trend on the slowest candle, a pullback on the middle one and a turn on the fastest, then enters with a 1:3 target. Long and short on scalping and intraday; only long on swing and long-term, because shares can't be sold short overnight.

**Replays and paper trading only.** In live mode the strategy refuses to start. Results on real data are in [trend-pullback-results.md](trend-pullback-results.md). Read them before trading it, even on paper.

## Rules

All decisions use completed candles and are made when an entry candle completes. For a short, everything is mirrored.

| Step | Candle | Rule for a long |
|---|---|---|
| Trend | trend | close above SMA 20, and (SMA − SMA three candles ago) / ATR of at least 0.10 |
| Regime | trend | ADX 14 above 20 and higher than three candles ago, DI+ above DI−, at least 5 apart, and at most 2 changes of sides in the last 10 candles |
| Impulse | pullback | a confirmed swing high and the higher low it came from |
| Pullback | pullback levels, measured on entry candles | 20% to 50% of the impulse given back |
| Turn | entry | pullback low, swing high, higher low, then a close above that swing high |
| Momentum | all | RSI 14: trend above 50, pullback rising over three candles, entry above 50 and rising |
| ADX confirmation | all | `adx_mode`, see below |
| Entry | entry | limit order at the broken swing high, valid for 5 entry candles |
| Stop | entry | 0.1 ATR below the higher low; rejected if further than 2 ATR from the entry |
| Exit | | target at 3 times the risk of the actual fill, stop, or the profile's square-off |

A swing is a candle whose high (low) is beyond the 2 candles before and after it. It is known, and used, only after the second candle to its right.

### Market regimes

| Regime | When |
|---|---|
| `BULLISH_TRENDING`, `BEARISH_TRENDING` | all conditions of the regime row hold |
| `RANGE_BOUND` | ADX at most 20, and DI less than 5 apart or changing sides more than twice |
| `TRANSITIONING` | anything else |
| `INSUFFICIENT_DATA` | not enough candles yet, or candles are missing |

### ADX confirmation

`NONE`, `HIGHER_ONLY` (rising on the trend candle), `TWO_OF_THREE`, `ALL_THREE`, and `ALL_THREE_ALIGNED`: rising on all three **and** DI on the trade's side on all three. Only the last one notices ADX rising in the opposite direction.

## States

```
WAITING_FOR_TREND -> WAITING_FOR_IMPULSE -> WAITING_FOR_PULLBACK -> WAITING_FOR_CONFIRMATION
   -> WAITING_FOR_ENTRY -> POSITION_OPEN -> POSITION_CLOSED -> WAITING_FOR_TREND
```

Each stock has its own state, and each impulse gives at most one setup. A setup ends early, always with its reason in the journal:

| Outcome | Reasons |
|---|---|
| `INVALIDATED` | `TREND:…`, `PULLBACK_TOO_DEEP`, `IMPULSE_EXTENDED` (went on before giving back 20%), `TREND_RESUMED_WITHOUT_CONFIRMATION`, `SESSION_END`, `CANDLES_MISSING` |
| `REJECTED` | `REGIME:…`, `MOMENTUM`, `ADX_CONFIRMATION`, `STOP_TOO_FAR`, `INVALID_RISK`, `OUTSIDE_ENTRY_WINDOW`, `ORDER_REFUSED:…`; several are possible |
| `MISSED` | the limit order ended unfilled: `ENTRY_EXPIRED`, `STOP_BREACHED`, `TREND:…`, `REGIME:…`, `MARKET_SESSION_ENDED`, `CANDLES_MISSING` |
| `TRADED` | |

A missed order is never counted as a trade. What the price did afterwards is recorded with the setup: came back later, reached the target without an entry, or broke the stop level.

While an order waits, trend and regime are checked again after every entry candle. The order's session, the session of the signal, of the fill and of the exit are stored separately. A position stays managed after its session ends.

## Where the specification left room

| Point | What it does |
|---|---|
| When filters are asked | Regime, momentum, ADX and stop distance are all asked when the turn confirms, not before the pullback. So every variant meets the same setups (except while it holds a position or an order), and each setup records what every filter would have said. The trend itself is checked all the time. |
| Start of the impulse | Must be a higher low (lower high). A low equal to the one before is neither. |
| Impulse of an earlier day | Not used on scalping and intraday. On swing and long-term setups live on overnight. |
| Pullback candles | The depth is followed on entry candles, so it isn't known late. A setup can be too deep the moment its impulse is confirmed: two pullback candles have passed by then. This is the most common way a setup ends. |
| One candle is both a swing high and a swing low | The kind that continues high, low, high comes first. Level and stop can then come from the same candle. |
| Price passes the impulse before the turn | The setup ends; the next impulse starts a new one. |
| Filling the limit order in a replay | A bar must trade at least one tick **beyond** the limit (`fill_through_ticks = 1`). A touch isn't a fill, because the order's place in the queue is unknown. |
| Entry and stop in one bar | Counts as a loss. Scalping and intraday are replayed on 1-minute bars. |
| Structure confirmation | Can't be switched off: entry and stop come from it. |
| `trend.dmi_direction_filter` | Off, because the regime filter already demands it. |
| Candles | Those of [`[trading_profiles]`](config.md). Scalping uses 15m/5m/2m here; long-term 1M/1W/1D. Change them there, not in the strategy. |
| Overnight orders | A limit order ends with the day and is sent again next morning until its 5 candles are over. |

## Settings

[config.example.toml](../config.example.toml) has an entry with every setting at its default. Unknown names and wrong types are refused. Some examples:

```toml
[[strategies]]
name = "trend_pullback"
class = "algotrade.strategies.trend_pullback:TrendPullbackStrategy"
symbols = ["NSE:RELIANCE", "NSE:SBIN"]
replay_only = true                        # remove for paper trading
allowed_sessions = ["opening", "closing"] # optional, see market-sessions.md
[strategies.params]
profiles = ["intraday", "scalping"]
quantity = 1
confirmation = { adx_mode = "HIGHER_ONLY" }
entry = { type = "BREAKOUT" }             # at the close of the confirmation candle
exit = { type = "STRUCTURAL_TRAIL" }      # no target; the stop follows each new higher low
```

`exit.type = "OPPOSITE_STRUCTURE"` leaves when the entry candle turns against the trade by the same rule that opened it. The protective stop applies in every case. `trend.slope_filter`, `market_regime.enabled`, `momentum.enabled` and `risk.stop_distance_filter` switch the filters.

## Variants

`--variants all`, or a list, replays each one on the same data and compares them. Thresholds come from the config; a variant sets only the switches.

| ID | What it is |
|---|---|
| V1 | trend, pullback, turn; enters at the breakout |
| V2, V3, V4 | adds regime; then momentum; then `ALL_THREE_ALIGNED` |
| V5, V6 | V4 with the retest entry; then the stop distance filter: the complete strategy |
| V7-opening, V7-mid, V7-closing | V6 in one market session |
| V8-trail, V8-structure | V6 with one of the two structural exits |
| F-momentum, F-stop, F-retest | V1 with only that component |
| A-higher, A-two, A-all, A-aligned | V1 with only that ADX mode (the regime filter already contains `HIGHER_ONLY`) |

## Commands

```bash
python -m algotrade replay --strategy trend_pullback --from 2025-12-17 --to 2026-12-16                  # as configured
python -m algotrade replay --strategy trend_pullback --from 2025-12-17 --to 2026-12-16 --variants V1    # one variant
python -m algotrade replay --strategy trend_pullback --profile scalping --csv-dir DIR --variants all
```

The configured strategy is always replayed as well, into the folder itself. A variant takes 5 to 15 seconds per stock and year.

| File | Content |
|---|---|
| `research.md`, `research.json` | the comparison: results, in and out of sample, funnel, filters, ADX, breakout against retest, regimes, walk-forward |
| `research_metrics.csv` | every figure by variant, sample, stock and session |
| `research_funnel.csv`, `regime_by_session.csv` | setups left after each step; market conditions at every pullback candle, traded or not |
| `variant-<id>/` | that variant's trades, reports and `replay.sqlite`, whose `setups` table has every setup with indicators, levels, checks, events and reasons |

How to read it: a range that includes zero means the figure can't be told from zero. Nothing is said from fewer than 30 cases. With this many variants, the best one in a table looks better than it is; the walk-forward table shows what choosing that way would have earned.

## Code

| File | Content |
|---|---|
| `params.py` | settings and variants |
| `rules.py` | indicators per candle, trend, regime, momentum, ADX modes |
| `structure.py` | swings, impulse, turn |
| `strategy.py` | the state machine and orders |
| `research.py` | the comparison report |
