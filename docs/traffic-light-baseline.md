# Traffic Light: baseline backtest

Version 1.0 of the rules in [traffic-light.md](traffic-light.md), on real Kite history, run on 17 December 2026. All trades are hypothetical. Settings and dates were fixed before the first run, nothing was optimized, and no period was left out.

## Result

**No version made money after costs, and none came near a 60% win rate.** The highest is 44% (RELIANCE, 15 minutes), where half the trades end at square-off instead of at the target.

- **NIFTY on 1 minute is the only one with a gross edge that is distinguishable from zero:** +0.09 R per trade, 95% interval +0.02 to +0.15. That is 2 index points per trade, or 0.008% of the index. An index can't be bought, and this is before any charges. The tax on selling a future alone is larger. Almost all of it came from shorts; longs earned +0.004 R.
- **NIFTY on 5 and 15 minutes:** no edge, even before costs.
- **RELIANCE loses on every candle after charges.** Charges are ₹1.43 per share per round trip. On 1 minute that is about 80% of the usual risk, so the strategy can't work there. The 5 and 15 minute versions earn ₹0.65 and ₹1.00 a share before charges.

With a 1:2 target, 33.3% winners break even before costs when every trade ends at its stop or target. The NIFTY 1 minute win rate is 36.6%.

## Settings

| | |
|---|---|
| Period | 17 December 2025 to 16 December 2026, 247 trading days |
| Instruments | NIFTY 50 index, as hypothetical points; RELIANCE, one share, as a check with something that can be traded |
| Candles | setup on 1, 5 or 15 minutes; every replay driven by 1-minute bars |
| Entry | intrabar break of the range, 09:30 to 14:45; square-off 15:10 |
| Target, stop | 1:2, other end of the range |
| Setups | first one kept; opening candle skipped on 1 minute only |
| Daily limit | stop after three losses in a row; no limit on trades (one trade a day is shown separately) |
| Slippage | one tick each way (₹0.05 on NIFTY, ₹0.10 on RELIANCE) |
| Charges | Zerodha intraday equity for RELIANCE; none for the index |

## Figures

NIFTY amounts are index points, RELIANCE amounts are rupees for one share. R is the profit divided by the risk of that trade. Intervals for R come from resampling whole days.

|  | NIFTY 1m | NIFTY 5m | NIFTY 15m | RELIANCE 1m | RELIANCE 5m | RELIANCE 15m |
|---|---|---|---|---|---|---|
| Trades | 1,720 | 775 | 384 | 1,403 | 568 | 361 |
| Win rate, net | 36.6% | 38.2% | 41.7% | 30.6% | 39.3% | 44.0% |
| 95% interval | 34 to 39% | 35 to 42% | 37 to 47% | 28 to 33% | 35 to 43% | 39 to 49% |
| Average winner | 36.27 (1.99 R) | 70.24 (1.65 R) | 86.43 (1.12 R) | 3.24 (1.18 R) | 7.20 (1.21 R) | 7.37 (0.97 R) |
| Average loser | −17.73 (−1.00 R) | −42.47 (−0.96 R) | −59.73 (−0.80 R) | −3.72 (−1.81 R) | −5.93 (−1.22 R) | −6.59 (−0.93 R) |
| Realized reward to risk | 1.98 | 1.72 | 1.40 | 0.65 | 1.00 | 1.05 |
| Gross P&L | 3,469 | 451 | 451 | −235 | 370 | 362 |
| Charges | none | none | none | 2,000 | 811 | 515 |
| Net P&L | 3,469 | 451 | 451 | −2,236 | −441 | −153 |
| Profit factor, net | 1.18 | 1.02 | 1.03 | 0.38 | 0.78 | 0.88 |
| Expectancy, gross R | +0.091 | +0.038 | −0.001 | −0.112 | +0.061 | +0.137 |
| Expectancy, net R | +0.091 | +0.038 | −0.001 | −0.898 | −0.263 | −0.089 |
| 95% interval | +0.02 to +0.15 | −0.05 to +0.12 | −0.11 to +0.11 | −0.98 to −0.82 | −0.37 to −0.15 | −0.20 to +0.02 |
| Max drawdown | 23.0 R | 44.2 R | 31.9 R | 1,259.6 R | 157.9 R | 37.9 R |
| Losses in a row, max | 15 | 11 | 9 | 17 | 10 | 9 |
| Median risk | 15.55 | 37.50 | 69.03 | 2.00 | 4.90 | 7.30 |
| Ambiguous bars | 26 | 0 | 0 | 46 | 1 | 0 |
| Closed at square-off | 1% | 15% | 45% | 2% | 28% | 50% |

### Gross result against costs

|  | NIFTY 1m | NIFTY 5m | NIFTY 15m | RELIANCE 1m | RELIANCE 5m | RELIANCE 15m |
|---|---|---|---|---|---|---|
| Gross per trade | 2.02 | 0.58 | 1.17 | −0.17 | 0.65 | 1.00 |
| That as % of the price | 0.008% | 0.002% | 0.005% | −0.013% | 0.049% | 0.075% |
| Charges per trade | not included | not included | not included | 1.43 | 1.43 | 1.43 |

### One trade a day

The shipped paper settings allow one trade a day. These are the first trades of each day from the runs above.

|  | NIFTY 1m | NIFTY 5m | NIFTY 15m | RELIANCE 1m | RELIANCE 5m | RELIANCE 15m |
|---|---|---|---|---|---|---|
| Trades | 247 | 247 | 244 | 247 | 242 | 234 |
| Win rate, net | 35.6% | 38.9% | 43.0% | 32.4% | 40.9% | 45.3% |
| Expectancy, net R | +0.067 | −0.000 | +0.039 | −0.705 | −0.160 | −0.075 |
| 95% interval | −0.12 to +0.24 | −0.16 to +0.16 | −0.11 to +0.18 | −0.88 to −0.53 | −0.32 to +0.01 | −0.21 to +0.06 |
| Net P&L | 646 | −625 | 743 | −392 | −124 | −79 |

### Long and short

Trades, win rate, net R per trade.

|  | NIFTY 1m | NIFTY 5m | NIFTY 15m | RELIANCE 1m | RELIANCE 5m | RELIANCE 15m |
|---|---|---|---|---|---|---|
| Long | 917, 34%, +0.00 | 400, 34%, −0.04 | 184, 40%, −0.03 | 703, 30%, −0.93 | 256, 36%, −0.33 | 162, 41%, −0.16 |
| Short | 803, 40%, +0.19 | 375, 42%, +0.13 | 200, 44%, +0.02 | 700, 31%, −0.87 | 312, 42%, −0.20 | 199, 46%, −0.03 |

### Time of entry

Trades, win rate, net R per trade.

|  | NIFTY 1m | NIFTY 5m | NIFTY 15m | RELIANCE 1m | RELIANCE 5m | RELIANCE 15m |
|---|---|---|---|---|---|---|
| 09:30 | 663, 36%, +0.08 | 237, 38%, −0.01 | 56, 54%, +0.13 | 517, 33%, −0.75 | 204, 40%, −0.17 | 41, 49%, −0.04 |
| 10:00 | 510, 36%, +0.07 | 158, 41%, +0.14 | 156, 38%, +0.01 | 369, 28%, −0.95 | 117, 41%, −0.23 | 146, 45%, −0.04 |
| 11:00 | 224, 38%, +0.13 | 87, 38%, +0.13 | 44, 36%, −0.05 | 192, 32%, −0.96 | 67, 40%, −0.25 | 61, 49%, −0.08 |
| 12:00 | 168, 38%, +0.12 | 106, 39%, +0.09 | 46, 48%, +0.12 | 155, 32%, −0.97 | 61, 36%, −0.40 | 40, 32%, −0.18 |
| 13:00 | 103, 35%, +0.03 | 119, 35%, −0.04 | 47, 45%, −0.16 | 102, 24%, −1.17 | 78, 36%, −0.46 | 41, 54%, −0.01 |
| 14:00 | 52, 42%, +0.25 | 68, 38%, −0.09 | 35, 31%, −0.14 | 68, 25%, −1.03 | 41, 39%, −0.27 | 32, 25%, −0.39 |

### By month

Total net R. December 2025 and 2026 are partial.

|  | NIFTY 1m | NIFTY 5m | NIFTY 15m | RELIANCE 1m | RELIANCE 5m | RELIANCE 15m |
|---|---|---|---|---|---|---|
| 2025-12 | −5.3 | +9.7 | −2.2 | −69.3 | −13.9 | −6.8 |
| 2026-01 | +7.5 | +0.6 | −4.0 | −111.9 | −17.2 | +3.4 |
| 2026-02 | +41.6 | −2.8 | −5.3 | −137.5 | −23.1 | −8.5 |
| 2026-03 | +26.9 | +1.5 | +6.8 | −64.2 | −8.4 | −6.1 |
| 2026-04 | +23.6 | −9.2 | −0.5 | −76.7 | −2.6 | −1.3 |
| 2026-05 | −0.5 | −7.6 | −9.3 | −90.1 | −16.2 | +3.5 |
| 2026-06 | −2.4 | −1.2 | −5.0 | −112.0 | −5.4 | +0.1 |
| 2026-07 | −9.2 | −7.3 | −9.1 | −99.9 | −29.5 | −9.1 |
| 2026-08 | +29.5 | −10.5 | +5.9 | −134.1 | −3.4 | −0.5 |
| 2026-09 | +10.9 | +6.2 | +13.9 | −143.2 | −20.5 | −4.9 |
| 2026-10 | +40.2 | +27.5 | +0.4 | −93.5 | −3.4 | −2.9 |
| 2026-11 | −4.4 | +16.0 | +8.1 | −78.3 | −7.0 | +4.6 |
| 2026-12 | −2.2 | +7.0 | +0.1 | −49.0 | +1.0 | −3.7 |
| Months above zero | 7 of 13 | 7 of 13 | 6 of 13 | 0 of 13 | 1 of 13 | 4 of 13 |

### Earlier and later days

The last 30% of days, set aside for later. Net R per trade.

|  | NIFTY 1m | NIFTY 5m | NIFTY 15m | RELIANCE 1m | RELIANCE 5m | RELIANCE 15m |
|---|---|---|---|---|---|---|
| Before 2026-08-28 | +0.089 | −0.041 | −0.076 | −0.917 | −0.304 | −0.106 |
| From 2026-08-28 | +0.095 | +0.215 | +0.182 | −0.855 | −0.172 | −0.051 |

The later days look better on NIFTY 5 and 15 minutes. That isn't a reason to choose them: nothing was selected on the earlier days, and the whole-period intervals include zero.

## Data

| | Bars | Expected | Missing |
|---|---|---|---|
| NIFTY 50 | 92,320 | 92,625 | 305, all on 8 November (a Sunday with a short special session) |
| RELIANCE | 91,030 | 92,625 | the same day, and 15:15 to 15:30 on every day from 3 August to 4 December |

The missing RELIANCE bars are after the 15:10 square-off, so they don't affect any trade. 8 November is included: two trades on each 1-minute run and one on NIFTY 5 minutes.

## What was checked

- A second implementation, written from the rules alone and sharing no code with the app, produced the same 5,211 trades in all six runs: same minute, direction, entry and exit price.
- In 73 trades one bar reached both the entry and the stop, or the stop and the target. All are counted as losses.

## Limits

- **Options weren't tested.** Kite has no prices for expired contracts, so a backtest of the option-buying mode would have to be invented.
- **Index points aren't a tradable result.** A future or an option has its own price, spread and charges.
- One tick of slippage is optimistic for a breakout entry, on RELIANCE at 1 minute most of all.
- One year, one index and one share. The account limits in `[risk]` aren't applied in a replay.
- The rules themselves couldn't be checked against the video (see the sources).

## Run it again

```bash
python -m algotrade replay --strategy traffic_light --profile intraday --timeframe 5m --from 2025-12-17 --to 2026-12-16
```

Add `--index-points` when the symbol is an index. `max_trades_per_day = 0` gives the figures above.

## Before any further research

1. Compare rows 12 and 15 of the rules with the video. Entering on a close instead of intrabar is a different strategy.
2. Only then vary one setting at a time, on days before 28 August 2026, and check once on the days after.
