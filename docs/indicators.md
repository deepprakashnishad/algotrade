# Indicators

Implemented in `algotrade/indicators.py`, with no third-party dependency. Every value is computed on **completed** candles only. `IndicatorSeries.update` ignores incomplete, duplicate and out-of-order candles.

## Candles

- Ticks are aggregated into 1, 2, 3, 5, 15 and 30-minute candles. Buckets are anchored at the 09:15 IST session open, the same way Kite charts align them. For example, 2-minute candles start at 09:15, 09:17, … 09:59, 10:01, and 15-minute candles start at 09:15, 09:30, 09:45.
- A candle completes on the first tick of the next bucket, or by the clock if no tick arrives, so quiet stocks still close on time.
- Kite has no 2-minute historical interval. 2-minute warm-up history is resampled from Kite 1-minute candles. 5- and 15-minute history comes straight from Kite.
- In replay, 2-, 5- and 15-minute candles are built from 1-minute bars with the same 09:15 anchoring.

## Definitions

| Indicator | Definition |
|---|---|
| SMA(n) | Simple mean of the last n closes. `None` until n candles exist. |
| True range | max(high − low, abs(high − prev close), abs(low − prev close)) |
| +DM / −DM | up = high − prev high, down = prev low − low. +DM = up if up > down and up > 0, else 0. −DM = down if down > up and down > 0, else 0. |
| Wilder smoothing | The first value is the sum of the first n−1 values (DM/TR) or the mean of n TRs (ATR). After that: S = S − S/n + x for sums, and ATR = (ATR × (n−1) + TR)/n. |
| +DI / −DI | 100 × smoothed ±DM / smoothed TR |
| DX | 100 × abs(+DI − −DI) / (+DI + −DI) |
| ADX | The first value is the mean of the first n DX values. After that it uses Wilder smoothing: ADX = (ADX × (n−1) + DX)/n. |
| ATR(14) | Wilder ATR, matching TA-Lib's convention. |
| Session VWAP | Σ(typical price × volume) / Σ volume, where typical price = (H+L+C)/3. Resets each trading day. Volume is the per-candle traded volume, derived from Kite's cumulative day volume. |
| Volume SMA(20) | SMA of per-candle volume |

The seeding follows TA-Lib's convention, so values match TA-Lib's `ADX`, `PLUS_DI`, `MINUS_DI`, `ATR` and `SMA` to within about 1e-14. `tests/test_mtf_integration.py::test_indicators_match_talib_reference` checks this whenever TA-Lib is installed.

## Warm-up

Wilder smoothing needs many candles before it stops depending on its seed. Signals are blocked until each stock has:

- 250 completed 2m candles (SMA200 plus a Wilder margin),
- 100 completed 5m candles,
- 60 completed 15m candles,
- non-null SMA200 on 2m and ADX on every timeframe.

At startup the app preloads `warmup_days` (default 5) of history. That is about 940 two-minute, 375 five-minute and 125 fifteen-minute candles. A restart in the middle of the day therefore warms up again from Kite history instead of starting cold. If a data gap is detected, the stock is marked degraded. No new setups are allowed until a backfill from Kite history completes and the series are rebuilt.

Indicators run across days without resetting (except VWAP), as Kite charts do. Overnight gaps therefore feed into the first ATR/DI values of each morning. This is intended: the 09:30 first entry gives the indicators 7 two-minute candles of today's data first.
