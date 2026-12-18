# Consolidation Breakout Continuation (CBC V1)

Class `algotrade.strategies.cbc:CBCStrategy`, version `CBC_V1`. It trades the continuation after a breakout (long) or breakdown (short) that the [consolidation scanner](scanners.md) has confirmed: an impulse away from the broken level, a controlled pullback, then a candle that resumes the move. Liquidity sweeps are not traded.

**Research and replays only.** The strategy refuses to start in paper or live mode; its `[[strategies]]` entry needs `replay_only = true`. No result is claimed for it. The 60–65% win rate and 1:3 reward-to-risk in its brief are research objectives. Nothing here says they are reached. See [Research](#research) for what would count as evidence.

## Two timeframes

| Role | Setting | Used for |
|---|---|---|
| `SCANNER` | the effective scanner's `timeframe` | finding and judging the breakout or breakdown, its freshness and proximity, invalidation |
| `EXECUTION` | `execution.timeframe` | execution ATR, impulse, pullback, confirmation candle, stop, holding time |
| `VOLUME` | chosen by the scanner | only when the scanner estimates volume from shorter candles that are neither of the above |

Scanner timeframes: 5m, 15m, 30m, 1h, 4h, 1d. Execution timeframes: 2m, 5m, 15m, 30m, 1h. The execution candles may not be longer than the scanner's. An intraday scanner timeframe must be a whole number of execution candles: 15m on 2m is refused. Checked combinations: 15m/15m, 15m/5m, 1h/1h, 1h/15m, 1h/5m, 1d/15m, 1d/5m, and 4h/1h. Timeframes are never fixed in the code; `timeframe` on the `[[strategies]]` entry is refused, because the two settings above decide.

## The effective scanner configuration

There is exactly one scanner configuration per deployment, resolved once at start-up and stored with every journalled opportunity and every research run:

1. `scanner.config_ref`: a saved scanner (by id, or by name ignoring case) from `scanner.store` (default `data/scanners.json`, read-only), **or** `scanner.params`: a full scanner configuration written inline. One of the two, never both.
2. `scanner.overrides` (only with `config_ref`) and `scanner.timeframe` are laid over it for this deployment only. The saved scanner is never changed.
3. The scanner's own validation checks the result (`clean`): unknown values, out-of-range numbers and unsupported timeframes are refused with the scanner's message.
4. CBC then refuses: a scanner of another kind, a missing or ambiguous `config_ref`, a timeframe CBC does not support, a scanner with breakouts and breakdowns both off, and `provisional = true`. CBC trades confirmed signals only.

Any error stops the deployment at start-up with a `ConfigError` in plain words. Two `[[strategies]]` entries are fully independent: each has its own settings, scanner configuration, candles and opportunities.

## States

```
WATCHING <-> EXTENDED -> IMPULSE <-> PULLBACK -> ENTRY_READY -> ENTERED -> COMPLETED
INVALIDATED or EXPIRED from any state before ENTERED
```

Every transition is recorded with its time, reason and facts. When an opportunity ends, its outcome, reasons, transitions, features, decision, trade and the full configuration go to the `setups` table (variant `V0`).

| Outcome | Meaning |
|---|---|
| `TRADED` | entered and closed |
| `REJECTED` | an entry was confirmed but refused: stop too tight or too wide, too far from the level, outside the entry window, the order refused, or not filled |
| `INVALIDATED` / `EXPIRED` | the setup failed or ran out of time before an entry |
| `SUPERSEDED` | a newer signal on the same stock replaced it before an entry |
| `NOT_ELIGIBLE` | the scanner signal never became an opportunity (see Activation) |

## Rules

Everything below is for a long. A short is the same code with every comparison mirrored (`sign = -1`). Decisions are taken only on completed candles. When a scanner candle and an execution candle complete at the same moment, the scanner is asked first, so an invalidation it sees counts before an entry at that moment.

### Activation

On each completed scanner candle, the scanner is evaluated for the stock, as of that moment, on the scanner candles completed by then. A breakout or breakdown **confirmed by that very candle** becomes an opportunity. Each scanner signal is looked at once (by its id: symbol, timeframe, range, confirmation candle, type), so one signal can lead to at most one trade.

It is `NOT_ELIGIBLE` when:
- the scanner's record has reasons against it other than where the price is now (`EXTENDED`, `BACK_THROUGH_LEVEL`): for example a volume or alignment filter of the scanner;
- the execution ATR is not ready (`INSUFFICIENT_EXECUTION_HISTORY`);
- or a CBC position in the stock is open (`POSITION_OPEN`): there is no averaging and no second position.

An opportunity still waiting for its entry is `SUPERSEDED` by a newer signal. It starts in `EXTENDED` when the last execution close is farther from the level than the scanner's `max_distance_atr` (in scanner ATR), otherwise in `WATCHING`.

The **execution ATR** (Wilder, `execution.atr_period`, default 14) of the execution candles completed by the activation is frozen for the whole opportunity. It is used once five periods of candles are known. The scanner's ATR is never used for the execution rules. It only measures distance from the level, the way the scanner does.

### On each later completed execution candle, in this order

1. **Freshness.** If the scanner would call the signal expired now (`age >= fresh_sessions`, the age counted as the scanner counts it), it ends `EXPIRED` / `SIGNAL_EXPIRED`.
2. **Setup timeout.** After `entry.max_setup_candles` execution candles without an entry: `EXPIRED` / `SETUP_TIMEOUT`.
3. **WATCHING / EXTENDED.** The impulse starts when the candle's high is at least `impulse.min_atr` execution ATR (default 1.0) above the breakout level. The impulse is anchored at the level. Otherwise the state switches between `EXTENDED` and `WATCHING` (`BACK_WITHIN_PROXIMITY`) by the close's distance from the level.
4. **Close through the level.** From the impulse on, a close below the level ends it `INVALIDATED` / `CLOSED_THROUGH_LEVEL`. An invalidated opportunity is never active again.
5. **IMPULSE.** A higher high extends the impulse. The first candle without one starts the pullback; the impulse high is frozen.
6. **PULLBACK.** The candle is first tried as the confirmation candle (below). If it is not one and makes a higher high than the impulse, the impulse starts again from it (`NEW_EXTREME`). Otherwise it is part of the pullback:
   - retracement `(impulse high - pullback low) / (impulse high - level)` above `pullback.max_retracement` (0.70): `RETRACEMENT_TOO_DEEP`;
   - more than `pullback.max_candles` (6) candles: `PULLBACK_TOO_LONG`.

The scanner can also end a waiting opportunity on its next candles: `SCANNER_SIGNAL_LOST`, `SCANNER_INVALIDATED` (it closed back inside), or `SIGNAL_EXPIRED`. Missing candles end it with `CANDLES_MISSING`.

### Confirmation candle (`entry.model = "continuation"`)

The candle is the confirmation when all of these hold:

| Condition | Default |
|---|---|
| the pullback before it has `pullback.min_candles` to `pullback.max_candles` candles | 2 to 6 |
| its retracement is between `pullback.min_retracement` and `pullback.max_retracement` | 25% to 70% |
| the candle closes above its open (in the signal's direction) | |
| the close is above the highs of the `entry.lookback` candles before it, not counting the candle itself | 2 |
| its low is not below the pullback low | |
| average pullback volume / average impulse volume at most `pullback.max_volume_ratio` | off (`volume_contraction = false`) |
| average pullback range / average impulse range at most `pullback.max_range_ratio` | off (`range_contraction = false`) |

The state becomes `ENTRY_READY` (`ENTRY_CONFIRMED`), and these limits are checked. Each one, if it fails, ends the opportunity `INVALIDATED` / `REJECTED`:

| Reason | Check |
|---|---|
| `SESSION_RESTRICTED` | entry outside the strategy's `windows` or the allowed market sessions |
| `EXTENDED_AT_ENTRY` | close farther from the level than the scanner's `max_distance_atr` (scanner ATR) |
| `STOP_TOO_TIGHT` | close − stop below `risk.min_stop_atr` (0.25) execution ATR |
| `STOP_TOO_WIDE` | close − stop above `risk.max_stop_atr` (2.0) execution ATR |

### Entry, stop and target

- **Stop:** pullback low − `risk.stop_buffer_atr` (0.10) × execution ATR. It is fixed and never widened.
- **Entry:** a market order at the **next tradable open** after the confirmation candle, with `paper.slippage_ticks` and any gap.
- **Fill checks:** the fill must be within the proximity limit and leave a risk between the minimum and maximum stop distance, measured from the actual fill. In the order this is `max_price` (the nearer of `level + max_distance_atr × scanner ATR` and `stop + max_stop_atr × ATR`) and `min_price` (`stop + min_stop_atr × ATR`). A fill outside them is skipped (`ENTRY_NOT_FILLED`).
- **Target:** `risk.target_rr` (default 3.0; 2, 4 and 5 in the research variants) × the risk from the actual fill.
- **Exits:** no partial exits, breakeven stop or trailing.
- **Exit order:** stop, target, `risk.max_holding_candles` execution candles if set (exit at the next open, `MAX_HOLDING`), and the square-off of the profile: same day for scalping and intraday, held overnight on swing. The scanner signal expiring does not close an open trade.
- **Ambiguous bars:** stop and target in one replay bar count as the stop (`ambiguous`).

### Baseline (`entry.model = "immediate"`)

The baseline enters at the next tradable open after the scanner signal, with no impulse or pullback. Its stop is at level − `stop_buffer_atr` × ATR. The stop limits, proximity, target and exits are the same, and it is refused if the price is back through the level (`BACK_THROUGH_LEVEL`). It exists only for comparison.

## Parameters

```toml
[[strategies]]
name = "cbc_v1"
class = "algotrade.strategies.cbc:CBCStrategy"
symbols = ["NSE:RELIANCE"]
replay_only = true                 # required: CBC V1 refuses paper and live
[strategies.params]
profile = "intraday"
[strategies.params.scanner]
config_ref = "My consolidation"    # a saved consolidation scanner, by id or name; or params = { ... }
timeframe = "15m"                  # overrides the saved scanner's timeframe for this deployment
overrides = { fresh_sessions = 3 } # more overrides of the saved scanner, for this deployment only
store = "data/scanners.json"
[strategies.params.execution]
timeframe = "5m"
atr_period = 14
[strategies.params.impulse]
min_atr = 1.0
[strategies.params.pullback]
min_candles = 2
max_candles = 6
min_retracement = 0.25
max_retracement = 0.70
volume_contraction = false
max_volume_ratio = 1.0
range_contraction = false
max_range_ratio = 1.0
[strategies.params.entry]
model = "continuation"             # or "immediate", the baseline
lookback = 2
max_setup_candles = 48
[strategies.params.risk]
stop_buffer_atr = 0.10
min_stop_atr = 0.25
max_stop_atr = 2.0
target_rr = 3.0
# max_holding_candles = 30         # execution candles; default: none
quantity = 1
```

Unknown settings are refused. Slippage comes from `paper.slippage_ticks` and charges from `[charges]`, the same as for every other strategy replay.

## Research

```bash
python -m algotrade replay --strategy cbc_v1 --from 2025-01-01 --to 2025-12-31 --variants all
```

This replays the deployment exactly as configured, and on the same data:

- `target_2r` to `target_5r`: the same deployment with each fixed target;
- `baseline`: the immediate entry.

Written next to the usual replay reports:

| File | Contents |
|---|---|
| `research.md` / `research.json` | per variant, for all days, in sample and out of sample: scanner signals, qualified entries, trades, win rate, average realised RR, gross and net expectancy in R, profit factor, max drawdown in R, MFE and MAE, average holding time, target and stop hit rates, charges, slippage per share, long and short separately |
| `research_metrics.csv` | the same figures |
| `research_rejections.csv` | why opportunities ended without a trade |
| `cbc_config.json` | the exact strategy and scanner configuration of every variant |

The split between in sample and out of sample is chronological (`--oos`, default the last 30% of days). The variants are fixed in advance; none is tuned on the data. Below 30 trades, a result is marked a screening sample.

What would count as evidence: a sample of real NSE data large enough for a confidence interval on expectancy that excludes zero, a positive net result after charges and slippage out of sample, and the result holding up across both directions, several timeframe combinations and time periods. Nothing of that has been run yet.

## Shared with CLSR V1

The lifecycle, the effective scanner configuration, the timeframe checks, the opportunity's bookkeeping, the pullback and confirmation-candle checks, the stop-distance and proximity limits and the research comparison are in `algotrade/strategies/consolidation_signals/`, shared with [CLSR V1](clsr.md#shared-with-cbc-v1). CBC's own rules are in `cbc/machine.py`. Moving them there changed no CBC rule; its tests are unchanged. The research tables gained an entry conversion column (trades / activated opportunities).

## Assumptions and limitations

- **Universe.** The replay trades the `symbols` of the entry, as they are today. There is no point-in-time universe, so survivorship bias is possible. Choosing symbols because the scanner liked them recently would bias results.
- **Same candles for scanner and strategy.** In a replay, the scanner reads the candles the replay built or fetched for the `SCANNER` role, not the scanner cache. NIFTY is not used as the calendar, so a missing candle of the stock itself isn't noticed by the scanner. Replay gaps are reported to the strategy and end a waiting opportunity.
- **The scanner's price** in a replay is the last execution close. That is the price the scanner's proximity and the `EXTENDED` check use.
- **Bar granularity.** Within a replay bar, the order of the high and the low is unknown. Stop-and-target bars count as stops. Intraday replays fetched from Kite run on 1-minute bars; swing replays on the execution candles.
- **Shorts** need a profile that sells intraday. On swing they can't be held overnight.
- **Stops are not rounded** to the tick in the replay. A broker would round them by up to one tick.
- **Volume** filters of the scanner use the candles the scanner asks for. When those are the execution candles, they are shared.
- **Hand-made data only so far.** The tests use hand-built candles. No replay on real data has been run or is reported here.
