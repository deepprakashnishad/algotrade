# Audit of the Opportunity Scanner: results

Made by audit.py from real Kite history; definitions and the decision rule, fixed beforehand, are in [protocol.md](protocol.md). Moves are % of the price; ranges are 95%.

New stocks: 182 stocks, 1245 sessions, 645,904 readings, 2021-12-01 to 2026-12-16. Studied stocks: 36, 134,457 readings. Calibration: 109,116 readings.

Usual and move recalculated from raw candles for about 12 readings per stock: largest difference 1.1e-16.

## Decision: ARCHIVED

| Criterion | Met | Value |
|---|---|---|
| 1. Probability: Brier score better than the base rate, groups within 3 points | **no** | improvement +0.00167, lower end +0.00140; largest miss 3.4 points |
| 2. Ranking, normalised: first 10 above average and correlation above both baselines | **no** | first 10 +0.240 (+0.219 to +0.260); against atr/usual -0.044 (-0.050 to -0.037); against usual +0.241 (+0.235 to +0.247) |
| 3. Ranking, absolute: correlation above both baselines | yes | against atr +0.008 (+0.004 to +0.011); against usual +0.021 (+0.020 to +0.023) |
| 4. Size: like-for-like error below both baselines | yes | against atr +0.002 (+0.000 to +0.004); against usual +0.005 (+0.004 to +0.006) |
| 5. Consistency: times, years, market volatility | **no** | years better (of 6): 0, 4, 4 |
| Same signs on the studied stocks | **no** |  |

## The session of 1 December 2026, 09:45, among all sessions at 09:45 (36 studied stocks)

| | That session | Average session | Share of sessions below it |
|---|---|---|---|
| Mean normalised move of all stocks | 0.83 | 1.04 | 28% |
| Mean move | +0.726 | +0.788 | 52% |
| Mean usual move | +0.910 | +0.791 | 78% |
| Share of big moves | 0.0% | 12.9% | 0% |
| Share that reached the expected move | 38.9% | 38.7% | 51% |
| First 10 minus the rest | -0.145 | +0.120 | 16% |
| Error: expected minus usual | +0.023 | +0.004 | 80% |

Sessions at 09:45 without any big move: 6.6%. With independent stocks and the stated chances it would be 0.82%.

## Size: is the expected move right on average?

| Set | Time | Mean expected | Mean usual | Mean move | Move / expected | Reached expected | Median of move / expected |
|---|---|---|---|---|---|---|---|
| Calibration | 09:45 | 1.068% | 1.022% | 1.020% | 0.956 | 38.4% | 0.75 |
| Calibration | 11:15 | 0.826% | 0.789% | 0.786% | 0.951 | 37.4% | 0.73 |
| Calibration | 13:15 | 0.563% | 0.533% | 0.532% | 0.945 | 36.1% | 0.69 |
| New stocks | 09:45 | 1.175% | 1.122% | 1.118% | 0.951 | 38.0% | 0.75 |
| New stocks | 11:15 | 0.882% | 0.841% | 0.839% | 0.951 | 37.3% | 0.73 |
| New stocks | 13:15 | 0.582% | 0.551% | 0.549% | 0.942 | 36.1% | 0.70 |
| Studied stocks | 09:45 | 0.829% | 0.791% | 0.788% | 0.951 | 38.7% | 0.77 |
| Studied stocks | 11:15 | 0.634% | 0.605% | 0.604% | 0.952 | 38.1% | 0.75 |
| Studied stocks | 13:15 | 0.417% | 0.394% | 0.393% | 0.943 | 36.7% | 0.72 |

By how high the usual move is compared with the stock's ATR, in fifths (new stocks, all times):

| Usual / ATR | Mean usual | Mean expected | Mean move | Move / expected | Big moves | Mean chance |
|---|---|---|---|---|---|---|
| lowest | 0.680% | 0.712% | 0.861% | 1.21 | 20.9% | 13.7% |
| 2 | 0.766% | 0.804% | 0.837% | 1.04 | 15.7% | 13.8% |
| 3 | 0.825% | 0.867% | 0.829% | 0.96 | 13.1% | 13.8% |
| 4 | 0.889% | 0.936% | 0.821% | 0.88 | 10.6% | 13.8% |
| highest | 1.029% | 1.080% | 0.828% | 0.77 | 7.5% | 13.7% |

## Probability

New stocks. A range clustered by session.

| Time | Last 5 days | Conditions | Readings | Predicted | Observed | Difference in points |
|---|---|---|---|---|---|---|
| 09:45 | normal | 0 | 66,695 | 10.7% | 10.5% | -0.2 (± 0.6) |
| 09:45 | normal | 1 | 43,463 | 13.1% | 13.5% | +0.4 (± 0.7) |
| 09:45 | normal | 2 | 26,934 | 15.5% | 15.3% | -0.2 (± 0.8) |
| 09:45 | normal | 3 | 19,323 | 19.1% | 18.5% | -0.6 (± 0.9) |
| 09:45 | normal | 4+ | 16,883 | 23.9% | 23.3% | -0.6 (± 1.5) |
| 09:45 | narrow | 0 | 23,740 | 7.9% | 7.9% | +0.0 (± 0.5) |
| 09:45 | narrow | 1 | 9,502 | 9.3% | 9.5% | +0.2 (± 0.9) |
| 09:45 | narrow | 2 | 4,535 | 12.9% | 11.4% | -1.5 (± 1.1) |
| 09:45 | narrow | 3 | 2,779 | 16.4% | 14.0% | -2.4 (± 1.5) |
| 09:45 | narrow | 4+ | 1,448 | 16.8% | 18.7% | +1.9 (± 2.3) |
| 11:15 | normal | 0 | 77,373 | 11.7% | 11.3% | -0.4 (± 0.6) |
| 11:15 | normal | 1 | 43,428 | 14.2% | 13.9% | -0.3 (± 0.7) |
| 11:15 | normal | 2 | 24,710 | 15.9% | 17.2% | +1.3 (± 0.9) |
| 11:15 | normal | 3 | 16,739 | 19.8% | 19.9% | +0.1 (± 1.0) |
| 11:15 | normal | 4+ | 11,048 | 25.0% | 24.6% | -0.4 (± 1.3) |
| 11:15 | narrow | 0 | 27,054 | 9.4% | 8.3% | -1.1 (± 0.5) |
| 11:15 | narrow | 1 | 8,072 | 12.1% | 10.8% | -1.3 (± 0.9) |
| 11:15 | narrow | 2 | 3,906 | 12.8% | 15.0% | +2.2 (± 1.5) |
| 11:15 | narrow | 3 | 2,217 | 13.7% | 17.0% | +3.3 (± 1.6) |
| 11:15 | narrow | 4+ | 755 | 16.9% | 20.3% | +3.4 (± 2.9) |
| 13:15 | normal | 0 | 65,046 | 11.9% | 11.2% | -0.7 (± 0.7) |
| 13:15 | normal | 1 | 46,555 | 14.4% | 13.9% | -0.5 (± 0.7) |
| 13:15 | normal | 2 | 27,288 | 15.7% | 16.1% | +0.4 (± 0.9) |
| 13:15 | normal | 3 | 18,963 | 18.3% | 19.6% | +1.3 (± 1.0) |
| 13:15 | normal | 4+ | 15,444 | 23.5% | 24.1% | +0.6 (± 1.5) |
| 13:15 | narrow | 0 | 23,120 | 9.9% | 8.6% | -1.3 (± 0.6) |
| 13:15 | narrow | 1 | 10,072 | 10.7% | 10.5% | -0.2 (± 0.8) |
| 13:15 | narrow | 2 | 4,610 | 13.7% | 13.0% | -0.7 (± 1.1) |
| 13:15 | narrow | 3 | 2,871 | 15.5% | 15.8% | +0.3 (± 1.5) |
| 13:15 | narrow | 4+ | 1,331 | 19.4% | 20.8% | +1.4 (± 2.4) |

| Set | Mean predicted | Observed | Brier, scanner | Brier, base rate | Improvement | Skill |
|---|---|---|---|---|---|---|
| New stocks | 13.8% | 13.6% | 0.11575 | 0.11742 | +0.00167 (+0.00140 to +0.00197) | 1.42% |
| Studied stocks | 13.8% | 13.3% | 0.11406 | 0.11539 | +0.00132 (+0.00094 to +0.00173) | 1.15% |

## Ranking: Spearman correlation within a session

| Set | Score | With the normalised move | With the absolute move |
|---|---|---|---|
| New stocks | Chance | +0.094 (+0.090 to +0.099) | +0.072 (+0.067 to +0.078) |
| New stocks | Expected | - | +0.171 (+0.165 to +0.177) |
| New stocks | ATR | - | +0.163 (+0.157 to +0.169) |
| New stocks | Usual | -0.147 (-0.151 to -0.142) | +0.150 (+0.143 to +0.156) |
| New stocks | ATR / usual | +0.138 (+0.135 to +0.142) | - |
| Studied stocks | Chance | +0.068 (+0.060 to +0.076) | +0.055 (+0.047 to +0.063) |
| Studied stocks | Expected | - | +0.114 (+0.106 to +0.121) |
| Studied stocks | ATR | - | +0.107 (+0.097 to +0.117) |
| Studied stocks | Usual | -0.151 (-0.158 to -0.144) | +0.095 (+0.087 to +0.103) |
| Studied stocks | ATR / usual | +0.143 (+0.137 to +0.150) | - |

## First 5, 10 and 20 stocks, minus the average stock of the session

In normalised move (1 = usual):

| Set | List | Scanner | By expected | By ATR | By usual | By ATR / usual |
|---|---|---|---|---|---|---|
| New stocks | First 5 | +0.219 (+0.192 to +0.248) | -0.160 (-0.184 to -0.134) | -0.130 (-0.162 to -0.095) | -0.294 (-0.314 to -0.273) | +0.490 (+0.440 to +0.558) |
| New stocks | First 10 | +0.240 (+0.219 to +0.260) | -0.152 (-0.170 to -0.134) | -0.112 (-0.136 to -0.085) | -0.268 (-0.284 to -0.253) | +0.405 (+0.376 to +0.443) |
| New stocks | First 20 | +0.209 (+0.193 to +0.226) | -0.138 (-0.151 to -0.126) | -0.076 (-0.095 to -0.057) | -0.234 (-0.246 to -0.222) | +0.321 (+0.304 to +0.342) |
| Studied stocks | First 5 | +0.103 (+0.085 to +0.123) | -0.132 (-0.146 to -0.117) | -0.074 (-0.093 to -0.054) | -0.214 (-0.227 to -0.202) | +0.253 (+0.236 to +0.271) |
| Studied stocks | First 10 | +0.068 (+0.057 to +0.081) | -0.112 (-0.121 to -0.102) | -0.055 (-0.068 to -0.043) | -0.170 (-0.179 to -0.161) | +0.190 (+0.179 to +0.202) |
| Studied stocks | First 20 | +0.016 (+0.010 to +0.023) | -0.080 (-0.086 to -0.074) | -0.043 (-0.052 to -0.036) | -0.111 (-0.118 to -0.104) | +0.103 (+0.097 to +0.109) |

In move in % of the price:

| Set | List | Scanner | By expected | By ATR | By usual | By ATR / usual |
|---|---|---|---|---|---|---|
| New stocks | First 5 | +0.408 (+0.374 to +0.443) | +0.551 (+0.505 to +0.603) | +0.442 (+0.393 to +0.499) | +0.450 (+0.406 to +0.502) | +0.019 (+0.000 to +0.036) |
| New stocks | First 10 | +0.322 (+0.300 to +0.345) | +0.442 (+0.410 to +0.478) | +0.378 (+0.343 to +0.418) | +0.366 (+0.336 to +0.398) | +0.014 (+0.001 to +0.026) |
| New stocks | First 20 | +0.234 (+0.217 to +0.250) | +0.337 (+0.316 to +0.360) | +0.311 (+0.287 to +0.336) | +0.283 (+0.262 to +0.306) | +0.008 (-0.002 to +0.018) |
| Studied stocks | First 5 | +0.095 (+0.083 to +0.109) | +0.126 (+0.113 to +0.141) | +0.115 (+0.099 to +0.133) | +0.099 (+0.086 to +0.113) | -0.014 (-0.023 to -0.006) |
| Studied stocks | First 10 | +0.064 (+0.055 to +0.073) | +0.092 (+0.083 to +0.102) | +0.084 (+0.074 to +0.096) | +0.075 (+0.066 to +0.084) | -0.009 (-0.015 to -0.003) |
| Studied stocks | First 20 | +0.032 (+0.028 to +0.037) | +0.048 (+0.044 to +0.053) | +0.043 (+0.037 to +0.050) | +0.041 (+0.036 to +0.046) | -0.005 (-0.008 to -0.001) |

Share of big moves:

| Set | All | First 5 | First 10 | First 20 | First 10 by ATR / usual |
|---|---|---|---|---|---|
| New stocks | 13.6% | 19.6% | 20.2% | 19.2% | 23.9% |
| Studied stocks | 13.3% | 16.1% | 15.4% | 13.8% | 18.6% |

Consistency of the scanner's first 10 (share of sessions and times):

| Set | More normalised move than the rest | More absolute move than the rest | Random lists of 10 it beats |
|---|---|---|---|
| New stocks | 71.2% | 81.7% | 69.0% (67.6% to 70.3%) |
| Studied stocks | 58.1% | 64.2% | 57.7% (56.4% to 59.0%) |

## Mean absolute error, percentage points

| Set | Time | Expected | Usual | ATR | Like for like: expected | usual | ATR |
|---|---|---|---|---|---|---|---|
| New stocks | all | 0.5985 | 0.5939 | 0.6063 | 0.5569 | 0.5617 | 0.5589 |
| New stocks | 09:45 | 0.7769 | 0.7721 | 0.7798 | 0.7284 | 0.7347 | 0.7299 |
| New stocks | 11:15 | 0.6046 | 0.6002 | 0.6139 | 0.5629 | 0.5676 | 0.5652 |
| New stocks | 13:15 | 0.4140 | 0.4095 | 0.4251 | 0.3795 | 0.3829 | 0.3817 |
| Studied stocks | all | 0.4103 | 0.4067 | 0.4110 | 0.3845 | 0.3874 | 0.3837 |
| Studied stocks | 09:45 | 0.5296 | 0.5261 | 0.5280 | 0.4998 | 0.5037 | 0.4986 |
| Studied stocks | 11:15 | 0.4184 | 0.4148 | 0.4177 | 0.3923 | 0.3952 | 0.3910 |
| Studied stocks | 13:15 | 0.2831 | 0.2792 | 0.2874 | 0.2613 | 0.2631 | 0.2614 |

Scanner's advantage (positive: lower error):

| Set | As shown, against usual | As shown, against ATR | Like for like, against usual | Like for like, against ATR |
|---|---|---|---|---|
| New stocks | -0.005 (-0.006 to -0.003) | +0.008 (+0.004 to +0.012) | +0.005 (+0.004 to +0.006) | +0.002 (+0.000 to +0.004) |
| Studied stocks | -0.004 (-0.005 to -0.002) | +0.001 (-0.002 to +0.004) | +0.003 (+0.002 to +0.004) | -0.001 (-0.002 to +0.001) |

Root mean squared error (fits a forecast of the mean):

| Set | Expected | Usual | ATR |
|---|---|---|---|
| New stocks | 0.8953 | 0.9027 | 0.8992 |
| Studied stocks | 0.5846 | 0.5883 | 0.5832 |

## Market-wide volatility and years (new stocks)

NIFTY's ATR on 2026-12-01 was higher than on 72% of the 250 days before.

Scanner's advantage over the stronger baseline: Ranking of the normalised move: rho norm atr/usual; Ranking of the absolute move: rho abs atr; Like-for-like error: fair atr.

| Sessions | Number | Normalised move | Predicted / observed big | Reached expected | First 10 minus average, normalised | Ranking of the normalised move | Ranking of the absolute move | Like-for-like error |
|---|---|---|---|---|---|---|---|---|
| All | 1245 | 1.05 | 13.8% / 13.6% | 37.1% | +0.240 (+0.219 to +0.260) | -0.044 (-0.050 to -0.037) | +0.008 (+0.004 to +0.011) | +0.002 (+0.000 to +0.004) |
| At 09:45 | 1245 | 1.05 | 13.4% / 13.2% | 38.0% | +0.248 (+0.223 to +0.273) | -0.031 (-0.039 to -0.024) | +0.008 (+0.004 to +0.012) | +0.001 (-0.001 to +0.004) |
| At 11:15 | 1245 | 1.05 | 13.8% / 13.6% | 37.3% | +0.258 (+0.231 to +0.284) | -0.043 (-0.051 to -0.035) | +0.010 (+0.006 to +0.014) | +0.002 (+0.000 to +0.005) |
| At 13:15 | 1245 | 1.06 | 14.2% / 13.9% | 36.0% | +0.213 (+0.190 to +0.238) | -0.058 (-0.066 to -0.050) | +0.006 (+0.001 to +0.011) | +0.002 (+0.000 to +0.004) |
| NIFTY's ATR before the scan: low | 461 | 1.07 | 13.8% / 13.9% | 37.7% | +0.277 (+0.247 to +0.307) | -0.037 (-0.047 to -0.028) | +0.011 (+0.006 to +0.016) | +0.001 (-0.001 to +0.002) |
| NIFTY's ATR before the scan: middle | 303 | 1.07 | 13.9% / 14.1% | 37.4% | +0.214 (+0.176 to +0.251) | -0.044 (-0.056 to -0.031) | +0.007 (-0.000 to +0.014) | +0.000 (-0.003 to +0.004) |
| NIFTY's ATR before the scan: high | 481 | 1.03 | 13.7% / 13.0% | 36.4% | +0.220 (+0.189 to +0.253) | -0.051 (-0.062 to -0.040) | +0.006 (+0.000 to +0.011) | +0.004 (+0.001 to +0.008) |
| Moves of all stocks that day, known afterwards: low | 415 | 0.82 | 13.0% / 7.5% | 28.5% | +0.265 (+0.237 to +0.293) | -0.035 (-0.045 to -0.026) | +0.011 (+0.005 to +0.016) | +0.008 (+0.005 to +0.012) |
| Moves of all stocks that day, known afterwards: middle | 415 | 0.98 | 13.7% / 11.4% | 34.8% | +0.257 (+0.222 to +0.291) | -0.039 (-0.048 to -0.029) | +0.008 (+0.004 to +0.013) | +0.002 (+0.000 to +0.003) |
| Moves of all stocks that day, known afterwards: high | 415 | 1.36 | 14.5% / 21.9% | 48.1% | +0.198 (+0.158 to +0.238) | -0.058 (-0.070 to -0.046) | +0.004 (-0.002 to +0.011) | -0.004 (-0.006 to -0.001) |
| 2021 | 23 | 0.94 | 13.1% / 10.8% | 33.8% | +0.181 (+nan to +nan) | -0.082 (+nan to +nan) | -0.008 (+nan to +nan) | +0.014 (+nan to +nan) |
| 2022 | 247 | 1.06 | 13.9% / 14.0% | 37.2% | +0.226 (+0.186 to +0.267) | -0.040 (-0.052 to -0.027) | +0.010 (+0.003 to +0.017) | -0.001 (-0.004 to +0.003) |
| 2023 | 245 | 1.08 | 13.8% / 13.7% | 36.3% | +0.300 (+0.254 to +0.346) | -0.020 (-0.034 to -0.006) | +0.016 (+0.008 to +0.024) | +0.004 (+0.001 to +0.008) |
| 2024 | 246 | 1.05 | 13.6% / 13.9% | 36.9% | +0.277 (+0.244 to +0.311) | -0.035 (-0.046 to -0.023) | +0.013 (+0.007 to +0.020) | +0.007 (+0.002 to +0.013) |
| 2025 | 248 | 1.04 | 13.7% / 13.1% | 37.8% | +0.221 (+0.179 to +0.264) | -0.057 (-0.068 to -0.047) | -0.000 (-0.007 to +0.006) | +0.001 (-0.001 to +0.003) |
| 2026 | 236 | 1.05 | 14.0% / 13.5% | 37.6% | +0.179 (+0.132 to +0.223) | -0.066 (-0.082 to -0.050) | +0.002 (-0.006 to +0.010) | -0.003 (-0.006 to +0.000) |

## Diagnosis: do the conditions add anything to the ATR?

| Set | Chance with move / ATR | The same, move from 15 minutes later | Late move: expected | Late move: ATR | Late move: usual |
|---|---|---|---|---|---|
| New stocks | +0.101 (+0.096 to +0.106) | +0.097 (+0.093 to +0.102) | +0.169 (+0.162 to +0.175) | +0.161 (+0.155 to +0.167) | +0.149 (+0.143 to +0.155) |
| Studied stocks | +0.074 (+0.066 to +0.082) | +0.071 (+0.063 to +0.079) | +0.115 (+0.107 to +0.122) | +0.108 (+0.098 to +0.118) | +0.098 (+0.090 to +0.106) |

Mean move / (ATR x constant) by number of conditions, new stocks, last 5 days not narrow:

| Time | 0 | 1 | 2 | 3 | 4+ |
|---|---|---|---|---|---|
| 09:45 | 0.88 | 0.97 | 1.04 | 1.15 | 1.34 |
| 11:15 | 0.86 | 0.96 | 1.06 | 1.17 | 1.34 |
| 13:15 | 0.81 | 0.91 | 0.99 | 1.12 | 1.27 |
