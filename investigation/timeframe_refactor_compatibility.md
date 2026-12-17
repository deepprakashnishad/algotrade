# Timeframe refactor compatibility report

## Baseline replay

Configuration:

- Profile: `scalping`
- Logical roles: `TREND=15m`, `PULLBACK=5m`, `EXECUTION=2m`
- Historical range: `2026-12-01` through `2026-12-15`
- Results directory: `data/replay_scalping`

## Exact compatibility check

The 79 trade rows in the new scalping replay were compared with the existing replay trade rows using:

- trade ID
- symbol
- variant
- entry timestamp
- exit timestamp
- entry price
- exit price
- net R
- exit reason

Result: **79 rows matched exactly**.

This establishes baseline compatibility for the original 15m/5m/2m configuration on the December replay data.

## Implementation notes

- The ADX strategy now resolves TREND/PULLBACK/EXECUTION roles from the selected profile.
- The default scalping profile maps to 15m/5m/2m and preserves the legacy baseline behavior.
- Replay and live wiring use the profile role timeframes rather than strategy-specific hardcoded 2m/5m/15m keys.
- Trade records include `profile` and `timeframes` metadata.
- Swing and long-term live execution remain disabled.
- Multiple profile instances can be enabled by setting `profiles = [...]` in strategy parameters.

## Correction (2026-12-17)

The exact match above was made before two later edits broke replay: Kite history was resampled to 2-minute bars before the replay, and the previous close was no longer recorded. Results produced in between (`data/replay_scalping_exact`, and the interrupted run in `data/replay`) are not valid. After the fix, the stored trades for HCLTECH, BHARTIARTL and ICICIBANK (76 of the 79) match again in every compared field under the original conditions.
