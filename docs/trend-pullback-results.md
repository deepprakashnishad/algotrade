# Trend Pullback: results

**In short: no variant made money after costs, on any profile.** The setup by itself is close to a coin toss before costs, and costs take a third to a half of the risk on every intraday trade. The aspirational 60% win rate is far away: with at least 30 trades, variants won 11% to 35%, and one of them 43% (60 trades, still a loss).

Version 1.0, replayed on 17 December 2026 on Kite 1-minute history from December 2021 to 16 December 2026. Twelve large NSE stocks, chosen before any result was seen: AXISBANK, BHARTIARTL, HDFCBANK, ICICIBANK, INFY, ITC, LT, MARUTI, RELIANCE, SBIN, SUNPHARMA, TCS. One share per trade, Zerodha charges, 1 tick of slippage on market orders, no account limits. Thresholds are the specification's; nothing was tuned. The rules are in [trend-pullback.md](trend-pullback.md).

R is the risk of the trade: entry to first stop. Ranges are 95% ranges that treat a day as one observation. If a range includes zero, the figure can't be told from zero.

## Main results

| Profile | Variant | Trades | Win rate | Before charges, R | Charges, R | After charges, R | Out of sample, R |
|---|---|---|---|---|---|---|---|
| Intraday 60m/15m/5m | V1 baseline | 1,207 | 33% | +0.034 (−0.043 to +0.111) | 0.339 | **−0.305** (−0.384 to −0.226) | −0.260 (355) |
| | V4 all filters, breakout | 135 | 32% | +0.029 (−0.191 to +0.250) | 0.309 | **−0.279** (−0.498 to −0.061) | −0.111 (31) |
| | V6 complete strategy | 60 | 33% | +0.150 (−0.240 to +0.539) | 0.472 | **−0.322** (−0.708 to +0.064) | −0.753 (10) |
| Scalping 15m/5m/2m | V1 baseline | 3,231 | 29% | +0.037 (−0.023 to +0.096) | 0.494 | **−0.458** (−0.519 to −0.397) | −0.566 (944) |
| | V4 all filters, breakout | 372 | 34% | +0.176 (+0.010 to +0.343) | 0.467 | **−0.291** (−0.460 to −0.122) | −0.437 (104) |
| | V6 complete strategy | 190 | 32% | +0.202 (−0.053 to +0.457) | 0.716 | **−0.514** (−0.777 to −0.252) | −0.361 (57) |
| Swing 1D/1h/15m, long only | V1 baseline | 175 | 14% | −0.180 (−0.434 to +0.074) | 2.079 | **−2.259** (−2.676 to −1.842) | −2.008 (35) |
| | V6 complete strategy | 13 | 31% | too few trades | | −1.951 | |

Out of sample is the last 30% of the days, from June 2025 (swing: July 2025), with the number of trades in brackets.

- V1 loses on every one of the 12 stocks, intraday and scalping.
- The target is 3 R, but winners average 1.3 R intraday after charges: 520 of 1,207 trades were squared off at 15:10 and only 115 reached the target.
- **Swing can't be judged with one share.** The flat ₹15.34 DP charge per sale alone is more than the risk of most trades. Before charges there is no sign of an edge either.
- Choosing the best variant so far at each point (walk-forward) lost 0.265 R per trade intraday and 0.348 R on scalping, both clearly below zero.

## What each component did

Net R per trade, with the number of trades.

| Variant | Intraday | Scalping |
|---|---|---|
| V1 trend, pullback, turn, breakout | −0.305 (1,207) | −0.458 (3,231) |
| V2 + regime | −0.327 (725) | −0.419 (2,144) |
| V3 + momentum | −0.345 (437) | −0.433 (1,438) |
| V4 + ADX on all three, aligned | −0.279 (135) | −0.291 (372) |
| V5 + retest entry | −0.361 (82) | −0.446 (248) |
| V6 + stop distance | −0.322 (60) | −0.514 (190) |
| V8-trail | −0.245 (60) | −0.461 (190) |
| V8-structure | −0.280 (60) | −0.389 (190) |
| F-momentum | −0.306 (745) | −0.460 (2,198) |
| F-stop | −0.370 (623) | −0.590 (1,484) |
| F-retest | −0.436 (853) | −0.630 (2,402) |

The stop distance filter makes things worse because a closer stop makes the same charges a larger part of the risk.

### Where setups end

| Step | Intraday V6 | Passed | Scalping V6 | Passed |
|---|---|---|---|---|
| Impulse in the trend direction | 22,371 | | 74,170 | |
| Pullback of 20% to 50% | 7,858 | 35% | 26,254 | 35% |
| Turn confirmed | 1,426 | 18% | 3,706 | 14% |
| Regime | 868 | 61% | 2,434 | 66% |
| Momentum | 519 | 60% | 1,606 | 66% |
| ADX, all three aligned | 148 | 29% | 397 | 25% |
| Stop distance | 114 | 77% | 304 | 77% |
| Order in entry hours | 106 | 93% | 287 | 94% |
| Entry filled | 60 | 57% | 190 | 66% |

The complete strategy finds about one intraday trade per stock and year.

## Sessions

Net R per trade, by session of the entry.

| | Opening | Mid | Closing |
|---|---|---|---|
| Intraday V1 | −0.295 (105) | −0.167 (394) | −0.383 (708) |
| Intraday V6 | −0.852 (8) | −0.079 (22) | −0.359 (30) |
| Scalping V1 | −0.261 (931) | −0.475 (1,217) | −0.608 (1,083) |
| Scalping V6 | −0.532 (69) | −0.086 (60) | −0.916 (61) |
| Candles without a trending regime, intraday | 65% | 64% | 62% |
| Candles without a trending regime, scalping | 61% | 61% | 69% |

- **The mid-session is not the weak one.** Intraday it has one percentage point more non-trending candles than the rest of the day, which doesn't matter in practice. On scalping candles it has five points fewer; the closing session is the weakest.
- **Leaving out mid doesn't help.** Intraday, with the regime filter passed, mid lost *less* than the other sessions (by 0.047 to 0.473 R). On scalping there was no measurable difference.
- The regime filter didn't measurably reduce losses in mid, on either profile.
- V7-mid has the best figure before charges on scalping (+0.680, 60 trades). It is the best of 18 variants, still negative after charges, and intraday has 22 trades. It isn't evidence.

## The ADX hypothesis

| Question | Intraday | Scalping |
|---|---|---|
| Rising on all three against not, net R in V1 | +0.064 (−0.175 to +0.303) | **+0.188** (+0.007 to +0.368) |
| Same before charges | +0.032 (−0.156 to +0.219) | **+0.155** (+0.016 to +0.294) |
| Rising on the trend candle only | +0.001 (−0.221 to +0.224) | +0.135 (−0.026 to +0.296) |
| Rising on two of three | +0.158 (−0.036 to +0.352) | **+0.160** (+0.017 to +0.303) |
| Every candle: further move when all three rise and agree, in ATR | **+0.065** (+0.042 to +0.088) | **+0.048** (+0.034 to +0.061) |
| Trades after a falling higher-timeframe ADX, against rising | −0.001 (−0.176 to +0.173) | **−0.135** (−0.261 to −0.009) |
| Trades after more than two DI crossovers, against fewer | +0.020 (−0.324 to +0.363) | +0.037 (−0.214 to +0.288) |

**Partly supported, and too small to pay for itself.** When ADX rises on all three timeframes, price does go on a little more: about 0.05 ATR over the next four pullback candles. On scalping the trades were better too, but still lost 0.306 R on average after charges. Intraday the trades show no measurable effect. Frequent DI crossovers showed no harm.

`ALL_THREE` and `ALL_THREE_ALIGNED` gave the same trades. Only 2 of 1,387 confirmed intraday setups had ADX rising on all three with DI against the trade, so in this strategy the alignment rule adds nothing.

## Breakout or retest

| | Intraday | Scalping |
|---|---|---|
| Limit orders | 1,225 | 3,341 |
| Filled | 853 (70%) | 2,402 (72%) |
| Missed, and reached the target without an entry | 125 | 333 |
| Net R per trade, retest (F-retest) | −0.436 | −0.630 |
| Net R per trade, breakout (V1) | −0.305 | −0.458 |
| Difference | **−0.131** (−0.196 to −0.066) | **−0.173** (−0.220 to −0.126) |
| Breakout result of setups the retest got | −0.519 | −0.667 |
| Breakout result of setups the retest missed | +0.180 | +0.079 |

**The better price doesn't pay.** The limit order gets the setups that come back, and those are the bad ones; the good ones leave without it. The closer stop also makes charges a larger part of the risk. Per setup, counting a missed one as zero, both entries lose the same. That the missed ones did better is only known afterwards, so it can't be traded.

## Checks

- For five stock and profile combinations a separate script, which shares no code with the app, recomputed every confirmed setup of V1 and F-retest from the raw minute file: indicators, regime, swings, depth, levels, stops, entries and exits. All agreed. (It first counted two targets as hit that price had missed by one tick.)
- The tests draw setups by hand and check long and mirrored short, and that later prices never change earlier decisions.

## Limits

- The twelve stocks are large and successful today, which favours long trades. That makes the result look better, not worse.
- Kite adjusts old prices for splits and bonuses, so a past tick or the brokerage cap isn't exact.
- All data was looked at once, for all variants. From now on these five years aren't an untouched holdout for any rule derived from this page; only newer days or other stocks are.
- Account limits aren't applied, and market depth isn't known. Real fills could be worse.

## What the evidence suggests next

1. **Don't trade it**, and don't add filters to it. Fewer trades didn't turn the result positive.
2. **Look for a larger edge before charges.** The baseline makes about 0.03 R; charges are 0.34 R intraday and 0.49 R on scalping. Tuning won't close a gap of ten times.
3. **The one lead is ADX rising on all three timeframes on scalping candles.** It deserves a single fixed test on stocks not used here. It must beat about 0.47 R of charges and has shown 0.153 R so far.
4. **The target may not fit the day.** 43% of intraday trades ended at square-off. Whether a closer target, fixed beforehand, does better is a question for the owner, and needs fresh data.
5. **Swing needs a realistic position size** before its costs mean anything.

## Repeating it

```bash
python -m algotrade replay --strategy trend_pullback --profile intraday --csv-dir DIR --variants all
```

`DIR` holds the 1-minute files. The full reports, with every variant by stock and session, are in `data/research/trend-pullback-v1/` on the owner's computer (not in git). They were made one stock at a time in parallel and merged by the same report code.
