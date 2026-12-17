# December replay investigation report

## Scope and exact replay identity

- Historical replay range: `2026-12-01` through `2026-12-15`.
- The stored replay contains five unique trading sessions: `2026-12-04`, `2026-12-07`, `2026-12-08`, `2026-12-09`, and `2026-12-11`.
- The replay generated 79 closed trade rows in `data/replay/trades.csv`.
- These rows are not a baseline-only journal: they contain all variants configured for replay (`V0`, shadow variants, and entry/exit variants).
- Baseline V0 contains only 7 of the 79 rows overall: HCLTECH 4, BHARTIARTL 2, and ICICIBANK 1.

## Executive findings

1. **No strategy-rule change was made.**
2. **No parameter optimization or additional filter was made.**
3. The large BHARTIARTL and ICICIBANK counts are aggregate shadow-variant counts, not unique baseline trades.
4. The HCLTECH 80% win rate is also aggregate over shadow variants and its “9 consecutive losses” are nine variant clones of one setup at 09:40 on 2026-12-07, not nine chronologically sequential unique losses.
5. The replay engine has a confirmed defect for CSV input: duplicate timestamps were not deduplicated before candle assembly. Kite-history fetching already deduplicates timestamps, and a regression fix now makes CSV replay do the same.
6. The replay engine has a confirmed database defect: repeated replay runs could leave stale `trades` and `setups` rows in `replay.sqlite`. Replay now clears replay-mode rows before a run.
7. The replay engine has a confirmed MFE/MAE defect for an OHLC bar that simultaneously breaches the stop and reaches the target: favorable `high` was omitted from excursion accounting. This is fixed and covered by a regression test.
8. Ambiguity is reported correctly as zero for trades in the stored CSV only because no trade was marked by the in-bar stop/target rule. Ambiguous setup bars are discarded and stored as setup outcomes rather than trade rows, so they do not increment `ambiguous_trades`.

## Evidence from the source and records

### Historical candles and chronology

- `fetch_kite_minutes()` combines Kite 60-day chunks and deduplicates bars with `{b.start: b}` in `algotrade/replay.py`.
- `load_csv()` was changed to deduplicate timestamps by retaining the last row for a timestamp and sorting chronologically. This prevents duplicate one-minute rows from entering aggregation.
- `run_replay()` builds `by_minute`, sorts timestamps, and processes each minute once in `algotrade/replay.py`.
- There are no duplicate timestamps in the HCLTECH/BHARTIARTL/ICICIBANK setup or entry rows in the stored trade records.

### Candle alignment and completed-candle use

- 2m, 5m, and 15m buckets use `09:15` plus bucket alignment through `bucket_start()`.
- 2m buckets correspond to 09:15–09:16, 09:17–09:18, and so forth.
- `_Agg.open_bucket()` closes a bucket when a gap causes a bucket transition.
- `_Agg.add()` closes a bucket only after the final minute of that 2/5/15-minute interval has arrived.
- `_close_2m()` creates and confirms setups only after a completed 2-minute candle is available.
- `ReplayView.ready()` requires 250 2m candles, 100 5m candles, 60 15m candles, and the configured indicators to exist. The defaults are in `strategies/mtf_adx/params.py`.
- Indicators are updated only by `IndicatorSeries.update()`, which accepts only completed candles and ignores duplicate/out-of-order starts.

### Indicators

- SMA20 and SMA200 are incremental SMA calculations in `algotrade/indicators.py`.
- Wilder ADX, +DI, -DI, and ATR follow Wilder seed/smoothing conventions and are validated against TA-Lib in the test suite.
- Session VWAP resets by trading date and is computed from completed timeframe candles.
- Indicator snapshots in `details.indicators` are the snapshot at setup, and the trade-level CSV exports the latest 2m/5m/15m snapshots.

### Unique setups and repeated variants

The stored replay has 79 rows, but only 7 are baseline V0.

| Stock | All replay rows | Unique entry timestamps | Unique setup timestamps | V0 rows | V0 wins/losses |
|---|---:|---:|---:|---:|---|
| HCLTECH | 45 | 6 | 4 | 4 | 3 / 1 |
| BHARTIARTL | 20 | 2 | 2 | 2 | 0 / 2 |
| ICICIBANK | 11 | 1 | 1 | 1 | 0 / 1 |

HCLTECH's 45 aggregate rows are clones of six entry timestamps across variants. Its 09:40 setup has nine variant rows at exactly the same timestamp and is the source of the apparent nine losses. It is not nine independent setups or nine separate chronological trades.

BHARTIARTL's 20 all-loss rows are clones of two entry timestamps. ICICIBANK's 11 all-loss rows are clones of one entry timestamp. This explains the repeated MFE/MAE quartiles: the same trade result is counted once per variant.

### Entry and OHLC execution behavior

- Replay entries fill at the trigger or at the bar open when the bar gapped through it.
- Entry slippage is virtual and applied by `VirtualBook`.
- Entry fill and actual entry price are stored in `theoretical_entry` and `entry_price`.
- Replay does not treat the entry minute as a complete intrabar execution sequence: entry-bar target credit is prohibited. It evaluates a setup crossing from the previous close and current bar high.
- If setup low is breached and the trigger is crossed in the same bar, the setup is discarded as `AMBIGUOUS_BAR`.
- If stop and target are both inside a later bar, replay assumes the stop and marks the trade ambiguous.

### MFE and MAE

- MFE/MAE are maintained by `Excursion` in `strategies/mtf_adx/exits.py`.
- `MFE` starts at entry and is updated from bar high/low.
- `MAE` starts at entry and is updated adversely.
- A prior implementation defect in `_manage()` used `pol.entry, low` for a stop-and-target ambiguous bar, omitting the bar's favorable high. This could understate MFE and missed R milestones. It is fixed to `pol.ex.update(high, low, now)`.
- Candle highs/lows from the entry bar are not included when entry occurs mid-bar; subsequent `_manage()` calls begin on later bars. Therefore the entry-bar pre-entry OHLC extreme is not double-counted.

### Ambiguous trades

- The stored trade rows report `ambiguous = 0` in every row.
- No completed trade in this replay was marked by the stop-and-target-in-one-bar rule.
- Ambiguous setup bars are not converted into trades; they are setup invalidations and explain discarding rather than a trade-level ambiguity count.
- `ambiguous_trades` aggregates only the trade field. It should not be expected to include discarded setup outcomes.

### HCLTECH nine consecutive losses

The apparent nine consecutive losses are one HCLTECH setup at 09:37 on 2026-12-07:

- Setup candle: `09:37`, OHLC `1474.6 / 1474.6 / 1471.6 / 1472.2`.
- Entry: `2026-12-07 09:40`.
- Entry price: `1474.65` after virtual slippage.
- Initial stop: `1471.55`.
- Exit: `1471.5`, `STOP_LOSS`, at 09:41.
- Gross R: `-1.0161`; net R: `-1.5211`.

The nine variants V0, V1, V2, V6, X1, X2, X3, X4, and X5 all executed this same setup and received this same loss. It is correctly chronological in the replay, but not nine independent setup occurrences.

The 2026-12-07 11:19 and 2026-12-09 12:47 winners are also repeated across variants, while E1 has two additional close-confirmation entries at 10:25 and 12:49. Thus the aggregate HCLTECH 45-trade result is a variant portfolio result.

## Gross versus charges and slippage

For the stored aggregate HCLTECH rows:

- Gross P&L: `₹153.35`.
- Charges: `₹72.9851`.
- Net P&L: `₹80.3649`.
- Gross R: `122.9498`.
- Net R: `66.2259`.

BHARTIARTL aggregate:

- Gross P&L: `-₹44.10`.
- Charges: `₹43.8911`.
- Net P&L: `-₹87.9911`.
- Gross R: `-20.4639`.
- Net R: `-40.8423`.
- Charges exceed 99.5% of gross absolute P&L.

ICICIBANK aggregate:

- Gross P&L: `-₹8.25`.
- Charges: `₹19.4579`.
- Net P&L: `-₹27.7079`.
- Gross R: `-11.7854`.
- Net R: `-39.5824`.

These values include entry and exit virtual slippage and round-trip Zerodha charges. Net R is materially worse for low-risk trades because fixed charges are a large fraction of the small price move.

## Realized RR and configured target

The target in HCLTECH's configured `EXTEND_3R_5R` policy is a target/extension mechanism, not a guarantee of realized 3R or 5R. Realized RR is calculated as:

`average winning net R / absolute average losing net R`.

For aggregate HCLTECH, the stored result is `2.2199 / 1.5211 = 1.4594`. This is below the 3R–5R strategy targets because realized average wins and losses depend on entry stops and exit policies, and are not equal to theoretical target labels. Thirty-five aggregate trades reached 3R and fifteen reached 5R, but reached-3R/5R milestones and final realized RR are different metrics.

## Identified defects and impact

| Defect | Impact before fix | Correction |
|---|---|---|
| CSV timestamps were not deduplicated | Duplicate source rows could be folded into an aggregate candle more than once | `load_csv()` now keeps the last row per timestamp and sorts |
| Replay SQLite retained stale replay rows | A later replay could leave old trades/setups in `replay.sqlite`, making database audit inconsistent | `_replay()` clears replay-mode trades and setups before each run |
| High extreme omitted in stop+target bar | MFE and 1R–5R milestones could be understated for ambiguous bars | `_manage()` now updates excursion with both high and low |

No strategy entry/exit rule or parameter was changed.

## Regression verification

- Full suite after fixes: `144 passed, 1 skipped`.
- Focused replay regressions cover stop-and-target ambiguity, CSV timestamp deduplication, and replay SQLite cleanup.
- A second Kite replay attempt was made for `2026-12-01` to `2026-12-15`, but Kite closed the historical-data HTTP connection during download, so it could not replace the stored artifacts in this session.

## Required artifact

- Trade-level output: `investigation/december_replay_trade_level.csv`
- This report: `investigation/december_replay_investigation.md`
