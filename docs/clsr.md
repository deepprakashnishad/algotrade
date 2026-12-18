# Consolidation Liquidity Sweep Reversal (CLSR V1)

Class `algotrade.strategies.clsr:CLSRStrategy`, version `CLSR_V1`. It trades the reversal after a liquidity sweep that the [consolidation scanner](scanners.md) has confirmed:

- a **bullish sweep** (a failed breakdown: below support and back inside) leads to a long;
- a **bearish sweep** (a failed breakout: above resistance and back inside) leads to a short.

Before entering, it waits on the execution candles for three things: a change of local structure, a reversal impulse, and a controlled pullback with a confirmation candle. Breakouts and breakdowns are not traded; [CBC V1](cbc.md) trades those.

**Research and replays only.** The strategy refuses to start in paper or live mode; its `[[strategies]]` entry needs `replay_only = true`. No result is claimed for it. The 60–65% win rate, the 1:3 reward-to-risk and the 4R and 5R targets in its brief are research objectives. Nothing here says they are reached.

## Two timeframes

| Role | Setting | Used for |
|---|---|---|
| `SCANNER` | the effective scanner's `timeframe` | the consolidation, support and resistance, the sweep and its extreme, scanner ATR, volume dominance and alignment, freshness and validity |
| `EXECUTION` | `execution.timeframe` | swing structure, structure shift, impulse, pullback, confirmation candle, execution ATR, stop, target, holding time |
| `VOLUME` | chosen by the scanner | only when the scanner estimates volume from shorter candles that are neither of the above |

There is no mandatory third timeframe. All durations are counted in candles of the timeframe that owns them: freshness in scanner candles, everything else in execution candles.

The supported timeframes, the checks on a pair, the effective scanner configuration (a saved scanner by `config_ref` or `params` inline, with timeframe and overrides for this deployment only, the saved scanner never changed) and the independence of several deployments are the same as for CBC; see [CBC V1: two timeframes](cbc.md#two-timeframes) and [the effective scanner configuration](cbc.md#the-effective-scanner-configuration). CLSR refuses a scanner with both sweep types off, or with provisional signals.

## States

```
WATCHING <-> EXTENDED -> STRUCTURE_SHIFT <-> PULLBACK -> ENTRY_READY -> ENTERED -> COMPLETED
INVALIDATED or EXPIRED from any state before ENTERED
```

Every transition is recorded with its time, reason and facts. Checks that failed without a change of state (a structure shift with too weak an impulse) are kept in `notes`. When an opportunity ends, its outcome, reasons, transitions, features, decision, trade and the full configuration go to the `setups` table (variant `V0`). The outcomes are the same as CBC's: `TRADED`, `REJECTED`, `INVALIDATED`, `EXPIRED`, `SUPERSEDED`, `NOT_ELIGIBLE`.

## Rules

Everything below is for a long after a bullish sweep. A short after a bearish sweep is the same code with every comparison mirrored (`sign = -1`): resistance for support, sweep high for sweep low, swing low for swing high. Decisions are taken only on completed candles. When a scanner candle and an execution candle complete at the same moment, the scanner is asked first.

### Activation

On each completed scanner candle, the scanner is evaluated as of that moment. A sweep whose **reclaim is confirmed by that very candle** becomes an opportunity, so nothing is entered retrospectively at the sweep extreme. Each scanner sweep is looked at once, which allows at most one trade per scanner event.

These are kept with the opportunity:
- the scanner's record: support, resistance, sweep extreme, penetration, scanner ATR, volume dominance score and class, alignment, confirmation volume ratio;
- the time of the first breach and of the reclaim, and the number of scanner candles the sweep took;
- the full scanner configuration.

It is `NOT_ELIGIBLE` when:
- the scanner has reasons against it other than where the price is now (`EXTENDED`, `BACK_THROUGH_LEVEL`, `OUTSIDE_RANGE`);
- the optional volume filters refuse it (`VOLUME_WEAK_DOMINANCE`, `VOLUME_ALIGNMENT`, `VOLUME_DOMINANCE_UNKNOWN`);
- the execution ATR is not ready (`INSUFFICIENT_EXECUTION_HISTORY`);
- or a position in the stock is open (`POSITION_OPEN`).

A newer signal supersedes an opportunity still waiting for its entry.

The opportunity starts with the last `structure.lookback_candles` (default 30) completed execution candles, so that swings formed during the sweep can be found. The **execution ATR** (Wilder, `execution.atr_period`, default 14) of the execution candles completed by the activation is frozen. The scanner's ATR only measures distance from the level, the way the scanner does.

### Swing pivots

A candle is a swing high when its high is above the highs of the `structure.pivot_left` (2) candles before it, and not below those of the `structure.pivot_right` (2) candles after it. Of equal highs, the first is the pivot.

A pivot is known only once its right-hand candles have completed; it is never used before. Unlike Trend Pullback's swings, highs and lows are not forced to alternate. The most recent swing high is the most recent one, even if an older one was higher.

### On each later completed execution candle, in this order

1. **Freshness.** If the scanner would call the signal expired now (`age >= fresh_sessions`, in scanner candles, counted as the scanner counts them): `EXPIRED` / `SIGNAL_EXPIRED`.
2. **Setup timeout.** After `entry.max_setup_candles` (48) execution candles without an entry: `EXPIRED` / `SETUP_TIMEOUT`.
3. **Sweep extreme.** A low below the sweep low (a wick is enough): `INVALIDATED` / `SWEEP_EXTREME_BROKEN`.
4. **Reclaim.** A close below the reclaimed support: `INVALIDATED` / `RECLAIM_LOST`. An invalidated opportunity is never active again.
5. **WATCHING / EXTENDED: structure shift.** The most recent swing high known once this candle has completed is the opposing swing; one this candle itself confirms counts. If the candle closes above it by more than 0 and by at least `structure.shift_atr` (0.05) execution ATR, the structure has shifted:
   - the broken swing high is frozen;
   - the **impulse anchor** is the lowest low after that swing up to this candle, all known by now (the latest if equal);
   - the **impulse extreme** is the highest high from the anchor up to this candle;
   - the impulse must be above 0 and at least `impulse.min_atr` execution ATR. The default 0 means off; otherwise the shift is noted as `WEAK_IMPULSE` and the state doesn't change.

   Without a known swing high, the opportunity stays `WATCHING`. Otherwise the state switches between `EXTENDED` and `WATCHING` by the close's distance from the support, measured against the scanner's `max_distance_atr` (in scanner ATR).
6. **STRUCTURE_SHIFT.** A higher high extends the impulse. The first candle without one starts the pullback.
7. **PULLBACK.** The candle is first tried as the confirmation candle (below). If it is not one and makes a higher high, the impulse goes on (`NEW_EXTREME`). Otherwise it is part of the pullback:
   - retracement `(impulse high - pullback low) / (impulse high - impulse anchor)` above `pullback.max_retracement` (0.70): `RETRACEMENT_TOO_DEEP`;
   - more than `pullback.max_candles` (6) candles: `PULLBACK_TOO_LONG`.

The scanner can also end a waiting opportunity on its next candles: `SCANNER_SIGNAL_LOST`, `SCANNER_INVALIDATED` (a close outside the range), or `SIGNAL_EXPIRED`. Missing candles end it with `CANDLES_MISSING`.

### Confirmation candle

This is the same check as CBC's: a pullback of 2 to 6 candles that gives back 25% to 70% of the impulse, and a candle that closes above its open, closes above the highs of the `entry.lookback` (2) candles before it (not counting itself), and leaves the pullback low intact. The volume and range contraction filters are optional and off. The state becomes `ENTRY_READY`, and these limits are checked. Each one, if it fails, ends the opportunity `INVALIDATED` / `REJECTED`:

| Reason | Check |
|---|---|
| `SESSION_RESTRICTED` | outside the strategy's `windows` or the allowed market sessions |
| `EXTENDED_AT_ENTRY` | close farther from the support than the scanner's `max_distance_atr` (scanner ATR) |
| `STOP_TOO_TIGHT` / `STOP_TOO_WIDE` | close − stop outside `risk.min_stop_atr` (0.25) to `risk.max_stop_atr` (2.0) execution ATR |
| `INSUFFICIENT_REWARD` | with `risk.reward_filter` (on): (resistance − close) / (close − stop) below `risk.min_available_rr` (default: the `target_rr`) |

### Stop models

| `risk.stop_model` | Long | Short |
|---|---|---|
| `local_structure` (default) | pullback low − `stop_buffer_atr` (0.10) × ATR | pullback high + buffer |
| `sweep_extreme` | sweep low − buffer | sweep high + buffer |

The model is chosen per deployment and compared as separate research variants. The stop is fixed at the entry decision and is never moved or widened.

### Entry, target and exits

- **Entry:** a market order at the next tradable open after the confirmation candle, with `paper.slippage_ticks` and any gap.
- **Fill checks:** the fill is checked again against the proximity limit, the stop-distance limits and, with the reward filter, the room to the opposite boundary. This uses the order's `max_price`: the nearest of the proximity limit, `stop + max_stop_atr × ATR` and `(resistance + k × stop) / (1 + k)` (with k the required RR). It also uses `min_price`: `stop + min_stop_atr × ATR`. A fill outside them is skipped (`ENTRY_NOT_FILLED`).
- **Target:** `risk.target_rr` (default 3.0; 2, 4 and 5 in research) × the risk from the actual fill.
- **Exits:** stop, target, `risk.max_holding_candles` if set, and the profile's square-off. Intraday never holds overnight. No partial exits, breakeven or trailing.
- **After the entry,** scanner expiry or invalidation doesn't close the trade.
- **Ambiguous bars:** stop and target in one replay bar count as the stop.

### Baseline (`entry.model = "immediate"`)

The baseline enters at the next tradable open after the scanner's reclaim. Its stop is beyond the sweep extreme by the same buffer, because there is no local structure yet. The stop limits, reward filter, target and exits are the same. It is refused if the price is back through the level (`BACK_THROUGH_LEVEL`). It exists only for comparison.

## Parameters

```toml
[[strategies]]
name = "clsr_v1"
class = "algotrade.strategies.clsr:CLSRStrategy"
symbols = ["NSE:RELIANCE"]
replay_only = true                 # required: CLSR V1 refuses paper and live
[strategies.params]
profile = "intraday"
[strategies.params.scanner]
config_ref = "My consolidation"    # a saved consolidation scanner, by id or name; or params = { ... }
timeframe = "1h"                   # this deployment only
overrides = {}                     # this deployment only
[strategies.params.execution]
timeframe = "5m"
atr_period = 14
[strategies.params.structure]
pivot_left = 2
pivot_right = 2
shift_atr = 0.05
lookback_candles = 30
[strategies.params.impulse]
min_atr = 0.0                      # 0: off
[strategies.params.pullback]
min_candles = 2
max_candles = 6
min_retracement = 0.25
max_retracement = 0.70
volume_contraction = false
max_volume_ratio = 1.0
range_contraction = false
max_range_ratio = 1.0
[strategies.params.volume]
min_dominance = "any"              # moderate, strong; needs the scanner's volume_dominance
alignment = "any"                  # aligned, not_conflicting
[strategies.params.entry]
model = "reversal"                 # or "immediate", the baseline
lookback = 2
max_setup_candles = 48
[strategies.params.risk]
stop_model = "local_structure"     # or "sweep_extreme"
stop_buffer_atr = 0.10
min_stop_atr = 0.25
max_stop_atr = 2.0
target_rr = 3.0
reward_filter = true
# min_available_rr = 3.0           # default: target_rr
# max_holding_candles = 30         # execution candles; default: none
quantity = 1
```

Unknown settings are refused. Entry hours come from the profile and the entry's `windows`, and market sessions from `[market_sessions]`. Slippage comes from `paper.slippage_ticks` and charges from `[charges]`, the same as for every strategy replay.

## Research

```bash
python -m algotrade replay --strategy clsr_v1 --from 2025-01-01 --to 2025-12-31 --variants all
```

This replays the deployment as configured, and on the same data:

- `target_2r` to `target_5r`: the same deployment with each fixed target;
- `stop_local_structure` and `stop_sweep_extreme`: each stop model;
- `baseline`: the immediate entry.

The files are the same as CBC's (`research.md`, `research.json`, `research_metrics.csv`, `research_rejections.csv`, and the configurations in `clsr_config.json`). The table for each variant adds entry conversion (trades / activated opportunities). CLSR adds these breakdowns per variant, each in `research_<name>.csv` and in `research.md`:

| Breakdown | Groups |
|---|---|
| `direction` | bullish sweeps (long), bearish sweeps (short) |
| `sweep_candles` | single-candle, multi-candle sweeps |
| `penetration` | sweep penetration 0–0.25, 0.25–0.5, 0.5–1, 1+ scanner ATR |
| `volume_dominance` | the scanner's dominance class |
| `volume_alignment` | aligned, neutral, conflicting, unknown |
| `reclaim_to_shift` and `shift_timing` | execution candles from activation to the structure shift: 1–3, 4–8, 9–16, 17+; average and median |
| `reward_filter` | entries confirmed, refused for insufficient reward, the rate |
| `opposite_boundary` | trades whose best price reached the opposite boundary before the exit |

Each group shows its opportunities, trades, win rate, net expectancy and profit factor, and is marked as a screening sample below 30 trades. The buckets were fixed before any data was seen.

The split between in sample and out of sample is chronological (`--oos`, default the last 30% of days). The variants are fixed in advance; none is tuned on the data, and nothing is to be chosen on the out-of-sample part. Unfavourable results are reported in the same tables as favourable ones.

## Shared with CBC V1

`algotrade/strategies/consolidation_signals/` holds what both strategies use. Each strategy's rules stay in its own `machine.py`.

| Module | What |
|---|---|
| `config` | scanner, execution and pullback settings; the effective scanner configuration; supported timeframe pairs; volume candles |
| `scanner` | the scanner asked about one stock at one moment from the strategy's candles |
| `setup` | the opportunity's candles and bookkeeping; impulse and pullback measurements; the confirmation candle; stop-distance and proximity limits; fill limits |
| `structure` | confirmed swing pivots (CLSR only so far) |
| `strategy` | the lifecycle: timeframes, history, activation, execution ATR, order, journal, refusing paper and live |
| `research` | the variant comparison and the per-strategy breakdowns |

The replay, fills, slippage, charges, square-off, the journal and the reports are the project's own, used by every strategy.

## Assumptions and limitations

- **No real data yet.** The tests use hand-built candles (including a two-day 1-hour consolidation built from 5-minute candles, in both directions). No replay on real data has been run, so there are no independently verified historical cases yet. The research command above is how they would be produced.
- **Universe.** It is the entry's `symbols` as they are today, with no point-in-time universe, so survivorship bias is possible.
- **Scanner inputs in a replay.** The scanner reads the replay's own candles: the stock's candles are the calendar (no NIFTY), and the price is the last execution close.
- **Opposite boundary rate.** It uses the trade's best price up to its exit (MFE), not beyond it.
- **Bar granularity.** Within a replay bar the order of the high and the low is unknown, and stop-and-target bars count as stops. Intraday replays fetched from Kite run on 1-minute bars.
- **Shorts** need a profile that sells intraday.
- **Stops are not rounded** to the tick in the replay.
- **Pre-activation shifts.** A structure shift that happened during the reclaim itself, before the scanner confirmed it, is not taken. The first candle after the activation that closes above the most recent swing high counts as the shift.
