# Audit of the Opportunity Scanner: protocol

Written on 17 December 2026, before any of the historical results below were calculated. The scanner, its conditions, thresholds and table are not changed. [audit.py](audit.py) does what this page says.

Trigger: the 09:45 scan of 1 December 2026 on 36 stocks. No big move, 14 of 36 and 3 of the first 10 reached the expected move, the first 10 moved less than the rest. That session was known when this was written; the failure of one session decides nothing here.

## Data

| Set | Stocks | Sessions | Independent of |
|---|---|---|---|
| **New stocks** (decides) | 182 NSE stocks with futures that were in no study | 1 December 2021 to 16 December 2026 | the table: other stocks and other days. The choice of conditions: other stocks, but that choice was made with 36 other stocks of these days in view |
| Studied stocks | the 36 of the scan | the same | the table: other days |
| Calibration | 24 of the 36 | until November 2021 | nothing; the table and every baseline constant come from here |

The 182 are today's F&O stocks, so stocks that lost their futures are missing. An earlier attempt at a check on them was stopped before it showed anything.

## Quantities

For a decision time (09:45, 11:15, 13:15): the **move** is abs(close at 15:00 / open of the first candle after the decision time - 1). **Usual** is its mean over the stock's last 20 days. **Normalised move** is move / usual; **big** is 2 or more. Predictions: **chance**, and **expected** = usual x the mean normalised move of the calibration readings with as many conditions.

## Baselines

- **Usual**: the 20-day mean itself.
- **ATR**: the mean true range of 14 days / last close, times one constant per decision time (mean of move / ATR on the calibration set).
- **Random**: the average stock of the session, and 200 random lists per session.

The size of a move is skewed: its mean lies above its median. The mean absolute error is smallest for a forecast of the median, so a forecast can win simply by being lower. Errors are therefore reported twice: **as shown**, and **like for like**, where every forecast is multiplied by its own constant per decision time (median of move / forecast on the calibration set).

## Ranking

Within a session and time. The scanner's order is the app's: chance, then expected. Scores against the normalised move: chance, against ATR / usual and usual. Scores against the absolute move: expected, against ATR and usual. Spearman correlation with averaged ties; mean move of the first 5, 10 and 20 minus that of all stocks.

## Statistics

One value per session (the mean of the three times, or one time), then a bootstrap of blocks of 10 sessions, 4,000 draws. Ranges are 95%. A difference counts if its range excludes 0.

Market volatility: (a) known at the scan: NIFTY's ATR against its own last 250 days, in thirds; (b) known only afterwards: the session's mean normalised move, in thirds.

## Decision

The scanner is kept only if, on the new stocks:

1. **Probability:** the Brier score is better than that of always saying the base rate, and no group with at least 500 readings is off by more than 3 points.
2. **Ranking, normalised:** the first 10 move more than the average stock, and chance correlates better with the normalised move than both baselines do.
3. **Ranking, absolute:** expected correlates better with the absolute move than both baselines do.
4. **Size:** the like-for-like error is lower than that of both baselines.
5. **Consistency:** the differences of 2, 3 and 4 against the better baseline have the right sign at all three times, in at least 5 of the 6 years 2021-2026 and in all three thirds of (a).

and the signs of 2, 3 and 4 are the same on the studied stocks. Otherwise it is archived: not used as a filter or an input of a strategy.

Where it fails is then named: **measurement** (definitions differ), **calibration** (the chances or sizes are off), **ranking** (it orders stocks no better than a baseline), or **no predictive power** (the conditions say nothing beyond the baselines). For the last one a diagnosis that does not count for the decision: the correlation of chance with move / ATR, where the baseline is taken out.

Also a diagnosis only: the same rankings when the move starts 15 minutes later.
