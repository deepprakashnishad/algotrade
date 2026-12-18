# H1, late-morning continuation: result

**FAILED: archived.** Frozen 2026-12-17T22:04:31, run once 2026-12-17T22:09:17. Definitions: [protocol.md](protocol.md). Made by run.py. Figures are bp per trade, 0.01% of the price, with 95% ranges.

## Criteria

| Criterion | Met | Value |
|---|---|---|
| 1. Mean after current costs at least +5 bp | **no** | +4.3 bp |
| 2. Its lower bound above 0 | **no** | -6.6 bp |
| 3. Above 0 with the stress spread | yes | +0.2 bp |
| 4. Better than random entries | yes | +20.4 bp, lower bound +9.5; coin flip p = 0.000 |
| 5. Not from one stock or year | **no** | 5 of 12 stocks and 3 of 6 years positive; without the best stock +0.5, without the best year +1.1 bp |
| 6. At least 300 trades | yes | 992 |
| 7. Positive on the survivorship group | **no** | -1.7 bp |

## Results

| | 12 stocks | Survivorship group, 18 stocks |
|---|---|---|
| Period | 2015-09-24 to 2021-11-30 | 2015-09-24 to 2021-11-30 |
| Trades, of days judged | 992 of 18145 | 1505 of 27274 |
| Days that ended early | 0 | 0 |
| Win rate after current costs | 48% | 47% |
| Before costs | +19.0 (+9.4 to +28.9) | +22.0 (+9.4 to +34.5) |
| After costs of the time | +7.7 (-2.0 to +17.7) | +1.6 (-11.3 to +14.3) |
| **After current costs** | +4.3 (-5.4 to +14.2) | -1.7 (-14.6 to +11.0) |
| ... stress spread, current fees | +0.2 (-9.5 to +10.1) | -14.8 (-28.2 to -1.9) |
| ... stress spread, fees of the time | +3.6 (-6.1 to +13.6) | -11.5 (-24.9 to +1.4) |
| ... Rs 2 lakh per trade | +9.0 (-0.7 to +18.9) | +3.0 (-9.9 to +15.7) |
| ... Rs 5 lakh per trade | +10.4 (+0.8 to +20.3) | +4.4 (-8.5 to +17.1) |
| Before costs, against NIFTY | +10.4 (+3.3 to +17.2) | +16.6 (+5.5 to +27.4) |
| Before costs, minus random entries | +20.4 (+10.5 to +30.4) | +23.9 (+10.6 to +36.9) |
| Random entries, before costs | -1.4 | -1.9 |
| Coin flip p | 0.000 | 0.000 |
| Costs: fees now | 10.6 | 10.6 |
| Costs: fees then | 7.2 | 7.3 |
| Costs: spread base | 4.1 | 13.1 |
| Costs: spread stress | 8.2 | 26.2 |

On days when none of the 24 searched stocks gave a signal: 195 trades, before costs +10.1 (-6.6 to +26.8), after current costs -4.6 (-21.4 to +12.1).
No price history at Kite: CAIRN, HDFC.

## 12 stocks, by stock

| Stock | Trades | Win rate | Before costs | After costs of the time | After current costs |
|---|---|---|---|---|---|
| AXISBANK | 89 | 56% | +18.8 | +7.4 | +4.1 (-33.7 to +39.8) |
| BHARTIARTL | 64 | 45% | +0.7 | -10.3 | -13.9 (-52.0 to +26.9) |
| HDFCBANK | 70 | 46% | +11.1 | -0.3 | -3.6 (-25.4 to +18.9) |
| ICICIBANK | 79 | 47% | +5.6 | -5.6 | -9.1 (-42.2 to +22.9) |
| INFY | 78 | 42% | +9.4 | -1.6 | -5.2 (-30.7 to +21.7) |
| ITC | 82 | 48% | +7.9 | -4.0 | -7.8 (-33.0 to +16.0) |
| LT | 87 | 48% | +24.7 | +13.1 | +10.0 (-14.4 to +34.0) |
| MARUTI | 104 | 51% | +35.3 | +23.9 | +20.6 (-1.3 to +42.6) |
| RELIANCE | 87 | 47% | +29.5 | +18.2 | +14.8 (-15.6 to +48.1) |
| SBIN | 78 | 55% | +63.5 | +52.0 | +48.7 (+10.6 to +85.9) |
| SUNPHARMA | 85 | 46% | +0.4 | -11.0 | -14.3 (-50.2 to +21.2) |
| TCS | 89 | 47% | +13.2 | +2.3 | -1.4 (-18.3 to +15.8) |

## 12 stocks, by year

| Year | Trades | Win rate | Before costs | After costs of the time | After current costs |
|---|---|---|---|---|---|
| 2015 | 28 | 61% | +38.7 | +28.5 | +23.9 (-1.8 to +48.5) |
| 2016 | 164 | 53% | +35.4 | +25.2 | +20.5 (-8.4 to +49.6) |
| 2017 | 175 | 46% | +10.5 | +0.5 | -4.1 (-22.5 to +13.2) |
| 2018 | 135 | 45% | +16.3 | +6.2 | +1.6 (-17.7 to +20.9) |
| 2019 | 150 | 50% | +11.5 | +1.4 | -3.2 (-26.7 to +20.0) |
| 2020 | 173 | 52% | +23.9 | +11.3 | +9.0 (-20.4 to +39.5) |
| 2021 | 167 | 42% | +12.5 | -2.3 | -2.2 (-23.7 to +19.8) |

## 12 stocks, by side

| Side | Trades | Win rate | Before costs | After costs of the time | After current costs |
|---|---|---|---|---|---|
| long | 578 | 46% | +15.2 | +3.9 | +0.5 (-13.4 to +15.0) |
| short | 414 | 52% | +24.3 | +12.9 | +9.5 (-8.6 to +29.5) |

## Survivorship group, by stock

| Stock | Trades | Win rate | Before costs | After costs of the time | After current costs |
|---|---|---|---|---|---|
| ACC | 85 | 39% | -22.2 | -33.7 | -36.8 (-66.1 to -8.7) |
| ADANIPORTS | 73 | 40% | -11.8 | -23.1 | -26.5 (-64.8 to +10.9) |
| AMBUJACEM | 75 | 45% | -9.7 | -21.5 | -24.8 (-53.5 to +2.3) |
| BAJAJ-AUTO | 73 | 51% | +28.1 | +17.0 | +13.5 (-16.9 to +42.2) |
| BANKBARODA | 87 | 55% | +26.4 | +7.6 | +4.2 (-49.4 to +54.2) |
| BHEL | 90 | 42% | +28.2 | +4.0 | +0.6 (-39.6 to +42.6) |
| BOSCHLTD | 78 | 36% | -13.2 | -24.4 | -27.8 (-60.3 to +4.5) |
| GAIL | 74 | 47% | -0.4 | -21.2 | -24.7 (-58.9 to +8.7) |
| IDEA | 94 | 34% | +36.2 | -45.2 | -48.4 (-115.7 to +19.1) |
| LUPIN | 78 | 45% | +7.8 | -4.1 | -6.9 (-38.8 to +24.4) |
| M&M | 88 | 44% | +3.6 | -7.6 | -11.0 (-46.1 to +21.1) |
| PNB | 87 | 56% | +70.6 | +46.6 | +43.3 (-2.0 to +88.0) |
| TATAMOTORS | 96 | 61% | +49.7 | +35.9 | +32.7 (-8.9 to +73.5) |
| TATAPOWER | 90 | 39% | -19.6 | -41.2 | -44.1 (-77.2 to -13.6) |
| TECHM | 81 | 52% | +17.6 | +6.3 | +2.7 (-27.4 to +32.3) |
| VEDL | 74 | 50% | +54.9 | +33.2 | +30.0 (-23.0 to +83.9) |
| YESBANK | 102 | 49% | +50.1 | +24.5 | +20.8 (-40.6 to +82.3) |
| ZEEL | 80 | 50% | +84.3 | +72.3 | +69.2 (-4.1 to +153.8) |

## Survivorship group, by year

| Year | Trades | Win rate | Before costs | After costs of the time | After current costs |
|---|---|---|---|---|---|
| 2015 | 40 | 50% | +62.9 | +47.4 | +42.7 (+0.2 to +75.6) |
| 2016 | 260 | 52% | +36.5 | +22.7 | +18.1 (-16.4 to +47.1) |
| 2017 | 214 | 41% | -0.1 | -13.0 | -17.6 (-43.0 to +7.6) |
| 2018 | 214 | 50% | +24.2 | +10.6 | +6.1 (-16.4 to +29.9) |
| 2019 | 243 | 46% | +21.9 | -1.0 | -5.5 (-34.4 to +24.8) |
| 2020 | 281 | 46% | +15.9 | -13.7 | -15.6 (-52.2 to +17.4) |
| 2021 | 253 | 44% | +24.6 | -3.0 | -2.9 (-41.9 to +34.3) |

## Survivorship group, by side

| Side | Trades | Win rate | Before costs | After costs of the time | After current costs |
|---|---|---|---|---|---|
| long | 819 | 42% | +6.2 | -13.1 | -16.4 (-33.6 to +0.5) |
| short | 686 | 52% | +40.9 | +19.2 | +15.9 (-3.6 to +34.4) |
