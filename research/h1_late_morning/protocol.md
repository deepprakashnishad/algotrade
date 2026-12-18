# H1, late-morning continuation: test protocol

Written on 17 December 2026, before any result of the rule on the test data was calculated. [rule.py](rule.py) is the exact definition; this page says the same in words. `freeze.json` holds the checksums of both, of the runner and of the price files, and the runner refuses to start if one of them differs or if a result already exists.

## Hypothesis

On days when a large NSE stock is unusually active by 11:15, a strong move since the open goes on until 15:00 by more than it costs to trade.

## Where it comes from

It was found by searching: 26 tests of the size of moves, 54 of their direction and 20 of holding for days, on 24 stocks from September 2015 to November 2021 and 36 stocks from December 2021 to December 2026, then 8 combinations. This was the best-looking one, so its past figures are flattering. The same code on that data, with the costs defined below:

| Data already seen | Trades | Before costs | Costs | After costs |
|---|---|---|---|---|
| 24 stocks, 2015-2021 | 1,834 | +17.2 bp | 16.7 bp | +0.6 bp |
| 24 stocks, 2021-2026 | 1,594 | +10.6 bp | 15.0 bp | -4.3 bp |
| 12 stocks, 2021-2026 | 832 | +3.6 bp | 14.6 bp | -11.1 bp |

1 bp is 0.01% of the price. The rule would not pass the criteria below on any of these.

## Is the test data untouched?

- The twelve stocks before 1 December 2021 were downloaded on 17 December 2026 with the rest, and a helper file with their daily conditions and moves was made along with the others. **No figure, table or chart of them was ever calculated or shown.** Their prices did enter one condition of other stocks (how many stocks are up), which is not part of this rule.
- **They are new stocks, but not new days.** The rule was found on 24 other stocks over the same days, and stocks move together. A pass is therefore weaker evidence than it looks. Two figures show how much: the result against NIFTY, and the result on days when none of the 24 stocks gave a signal.

## Data

- 15-minute candles from Kite, adjusted for splits and bonuses. Index 0 starts at 09:15.
- Primary universe: AXISBANK, BHARTIARTL, HDFCBANK, ICICIBANK, INFY, ITC, LT, MARUTI, RELIANCE, SBIN, SUNPHARMA, TCS.
- Period: from 2 February 2015 to 30 November 2021. The first 161 days or so only build up history, so trades start around September 2015.
- A candle with a price of zero is bad data and counts as missing. A day can be judged if the eight candles until 11:15 exist for the stock and for NIFTY. Days that end early are kept, with the last candle until 15:00 as the exit, and are counted.

## The rule

Everything is known at 11:15. "Usual" values come from completed earlier days. ATR is the mean true range of the last 14 completed days, divided by the last close.

**Nine size conditions.** Each is true if today's value is above the 80th percentile of the stock's own values at 11:15 on its last 250 judged days (at least 100), today not included.

| # | Condition | Value at 11:15 |
|---|---|---|
| 1 | Relative volume | volume 09:15-11:15 / mean of the same two hours on the last 20 days |
| 2 | Range so far | (high - low since the open) / last close / ATR |
| 3 | Size of gap | abs(open / last close - 1) / ATR |
| 4 | Size of day move | abs(price / last close - 1) / ATR |
| 5 | Index: size of move | abs(NIFTY / its last close - 1) / NIFTY's ATR |
| 6 | Straight path | abs(price - open) / sum of the moves between candle closes |
| 7 | Yesterday's range | true range of the last day / last close / ATR |
| 8 | Narrow last 5 days | -(mean true range of 5 days / of 20 days) |
| 9 | Volatility above its 60-day level | ATR / (mean true range of 60 days / last close) |

Conditions 6 and 9 did not predict the size of a move, and 8 predicts smaller ones. They are kept because the hypothesis was found with them counted; removing them now would be tuning.

**Trade** if at least **five** of the nine are true, and the move since the open, abs(price / open - 1) / ATR, is above its own 80th percentile (same 250 days).

**Direction:** long if the price at 11:15 is above the open, short if below. **Entry:** open of the 11:15 candle. **Exit:** close of the 14:45 candle, at 15:00. No stop, no target, equal money per trade, at most one trade per stock and day. A gap of 20% or more is skipped.

## Costs

**Spread and slippage**, taken off both fills:

| Level | Each side |
|---|---|
| base | 2 bp, and at least 1 tick (0.05) |
| stress | 4 bp, and at least 2 ticks |

No historical quotes are available. 2 bp is NSE's average impact cost of NIFTY 50 stocks for an order of Rs 50 lakh in March 2019 ([source](https://freefincal.com/impact-cost/)), which includes half the spread. Orders here are far smaller, but they are sent at once at a busy moment. Prices are adjusted for later splits, so one tick weighs more here than it did then; that makes costs too high rather than too low.

**Fees**, Zerodha intraday (MIS):

| | Then | Now |
|---|---|---|
| Brokerage per order | 0.01% until March 2020, then 0.03%; at most Rs 20 ([source](https://tradingqna.com/t/im-glad-that-zerodha-is-financially-strong-in-a-challenging-environment-but-why-the-change-in-minimum-brokerage/74161)) | 0.03%, at most Rs 20 |
| STT, on the sale | 0.025% | 0.025% |
| NSE charge, both sides | 0.00325%; 0.00345% from January 2021 ([6% rise](https://www.business-standard.com/amp/article/markets/nse-rolls-back-hike-in-transaction-charges-increases-contribution-to-ipft-123032400963_1.html), [rates](https://zerodha.com/marketintel/bulletin/347967/revision-in-transaction-charges-and-stt-from-1st-april-2023)) | 0.00307% |
| SEBI fee per crore, both sides | Rs 20; 15 from April 2017; [10 from April 2019](https://taxguru.in/sebi/7-key-decisions-taken-sebi-board-meeting-dated-march-01-2019.html); [5 from June 2020 to March 2021](https://studycafe.in/sebi-reduces-broker-turnover-fees-and-filing-fees-for-issuers-88262.html); then 10 | Rs 10 |
| Service tax, later GST | 14%; 14.5% from 15 November 2015; 15% from June 2016; 18% from July 2017 | 18% |
| Stamp duty | 0.002% both sides (Maharashtra's rate); 0.003% on the purchase from July 2020 | 0.003% on the purchase |

Assumptions that no dated source confirmed: the day of the brokerage change within April 2020, the NSE rate before 2021 (from the 6% rise), the month of the 2017 SEBI cut, the service tax steps before June 2016, and the stamp duty before July 2020. Together they are worth less than 1 bp, apart from the brokerage date.

Order size: Rs 20,000, the app's limit. Up to about Rs 66,000 the result in bp is the same. Rs 2 lakh and Rs 5 lakh are reported too.

## Statistics

Three methods, because trades of one day depend on each other: a bootstrap of blocks of 5 trading days with all stocks in them (10,000 draws, seed 20261217), errors clustered by day, and errors clustered by day and stock. Two-sided 95% ranges come from the bootstrap. The **lower bound** in the criteria is the lowest one-sided 95% bound of the three.

**Random benchmark.** For each trade: the same stock, hours and direction on the 10 days, within 60 judged days before or after, without a rule trade, whose number of true size conditions is closest. Additionally, a coin-flip test: directions are reversed at random for whole days, 10,000 times.

## Pass criteria

All of them, for the primary universe:

1. Mean after **current** fees and base spread of at least **+5 bp** per trade: about a third of the costs as a margin.
2. Its lower bound is above 0.
3. Still above 0 with the stress spread.
4. Better than the random benchmark, with a lower bound above 0, and coin-flip p below 0.05.
5. After costs positive in at least 8 of 12 stocks and at least 4 of the 6 years 2016-2021, and still positive without the best stock and without the best year.
6. At least 300 trades.
7. Survivorship check: after costs positive on the group below as well.

**Chance of passing.** About 900 trades are expected, with a standard error of about 6.3 bp. If the true effect before costs were 17 bp, as where it was found, criteria 1 and 2 would be met in only about 6% of cases; at 25 bp in 38%; at 35 bp in 90%. So a failure will not prove that there is no effect. It will show that the effect is not shown to be large enough to trade.

## Survivorship

The twelve were chosen in 2026 because they are large now. Wikipedia's [table of index changes](https://en.wikipedia.org/wiki/NIFTY_50), rolled back from the present list, gives exactly 50 members after every step. All twelve were NIFTY 50 members for the whole period. But being chosen for having lasted is still a selection.

The check is therefore the rest of the NIFTY 50 of 28 September 2015, 20 stocks that were in none of the studies, whatever became of them: ACC, ADANIPORTS, AMBUJACEM, BAJAJ-AUTO, BANKBARODA, BHEL, BOSCHLTD, CAIRN, GAIL, HDFC, IDEA, LUPIN, M&M, PNB, TATAMOTORS, TATAPOWER, TECHM, VEDL, YESBANK, ZEEL. They are downloaded only after the freeze and followed until November 2021 even if they left the index. Stocks without history at Kite are listed as missing.

The 24 stocks of the search contain 6 that joined the index later (BAJFINANCE, BRITANNIA, EICHERMOT, JSWSTEEL, TITAN, UPL), so that search did have this bias.

## Reported in any case

Results before costs, with fees of the time and with current fees, at three order sizes and both spreads; by stock, by year, long and short; against NIFTY; on days without a signal in the 24 stocks; the survivorship group; days that ended early.

## Afterwards

- The test is run once. No threshold, filter, stock, time or cost is changed after the result.
- **Fail:** the hypothesis is archived, with this protocol and the result.
- **Pass:** it is called a promising hypothesis, not a validated or profitable strategy, and is then followed on new days only.
