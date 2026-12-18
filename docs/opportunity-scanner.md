# Opportunity Scanner (archived)

> **Archived on 17 December 2026.** Audited on 182 other stocks from December 2021 to December 2026, it did not rank stocks consistently better than simple baselines. Don't base decisions on it, don't use it as an input to a strategy or pipeline, and don't tune it. See [the audit](#the-audit).

The command and the dashboard page still work, for looking things up.

It estimates which stocks move more than usual until 15:00. It says **nothing about the direction**. It isn't a strategy: it gives no signal and places no order, and the trading loop doesn't use it.

```bash
python -m algotrade scan                              # all F&O stocks, last decision time that has passed
python -m algotrade scan --symbols RELIANCE,LT,TCS    # other NSE stocks
python -m algotrade scan --date 2026-12-16 --at 11:15 # an earlier moment
python -m algotrade scan --csv-dir DIR                # 15-minute <SYMBOL>.csv files and NIFTY_50.csv
```

Without `--symbols` it takes every NSE stock with futures and options (218 in December 2026), whatever the config file says. From Kite it needs a valid login. The first scan loads about 19 months of 15-minute candles per stock and keeps them in `data/history-15m/`; later scans need one request per stock. Scanners keep other timeframes in `data/history-<timeframe>/`; see [scanners](scanners.md#prices).

## On the dashboard

The **Opportunities** page scans all F&O stocks, your watchlist, the 36 large stocks of the study, or up to 60 stocks of your choice. One scan covers every decision time of the day that has passed. It shows the chance per stock against an average day, the expected move against the usual one, and which conditions are true. For a day that is over it also shows what really followed.

- Nothing is scanned until you press **Scan now**. The page says when newer prices should be ready: just after 09:45, 11:15 and 13:15.
- For all F&O stocks the very first scan takes about five minutes, later ones one to two. In market hours it asks Kite at most twice a second.
- Scans and live trading share one request limit inside the app, so a scan can't push gap recovery over it. A scan and a replay don't run at the same time.
- The last result is kept until AlgoTrade is restarted.

## Output

| Column | Meaning |
|---|---|
| Chance of big | How often days like this one had a big further move: at least twice the stock's usual one |
| Usual | The stock's mean move from this time until 15:00 on the last 20 days, up or down |
| Expected | The usual move times the mean of (move / usual move) on days like this one. A mean, not a likely value: about 37% of moves reach it |
| Big from | Twice the usual move |
| Conditions | Which of the conditions below are true |

The highest chances are about 25%, against 14% on an average day. So even at the top of the list, three of four stocks do **not** make a big move.

## Conditions

Decision times are 09:45, 11:15 and 13:15. A condition is true if today's value is above the 80th percentile of the stock's own values at that time on its last 250 judged days. Everything uses completed candles. ATR is the mean true range of the last 14 days.

| Condition | Value | 09:45 | 11:15 | 13:15 |
|---|---|---|---|---|
| relative volume | volume since the open / mean of the last 20 days until the same time | yes | yes | yes |
| range so far | (high - low) / ATR | yes | yes | yes |
| size of gap | distance from the last close to the open / ATR | yes | yes | yes |
| size of day move | distance from the last close to the price / ATR | yes | yes | yes |
| index: size of move | the same for NIFTY | yes | no | yes |
| yesterday's range | yesterday's true range / ATR | yes | yes | yes |
| narrow last 5 days | mean range of 5 days / of 20 days, at its lowest | lowers it | lowers it | lowers it |

A straight path and volatility above its 60-day level were studied too, but did not predict size, so they aren't used. The index's move was not confirmed at 11:15.

## The audit

The rules for the decision were written down before any historical result was computed: [protocol](../research/opportunity_audit/protocol.md), [all results](../research/opportunity_audit/results.md).

| Question | Answer on the 182 stocks |
|---|---|
| Are the columns measured the same way? | Yes. Usual, Expected, Big from and Really moved all use the move from the first price after the scan to 15:00, without its sign |
| Are the chances right? | On average: 13.8% predicted, 13.6% observed. But they explain only 1.4% of the uncertainty, and two small groups were off by more than the limit of 3 points |
| Does it rank by move relative to usual? | Better than chance (correlation 0.09), but worse than ATR / usual move (0.14), in every year |
| Does it rank by move in %? | Slightly better than ATR (0.171 against 0.163), with no advantage left in 2025 and 2026 |
| Is the expected move closer than the usual one? | No as shown: mean absolute error 0.599 against 0.594 points. Yes by 0.005 points once all are scaled alike |

The main fault is the construction: the chance ignores how high the usual move already is against the ATR. Where it is highest, big moves followed 7.5% of the time; where it is lowest, 20.9%. The chance says about 14% for both.

The conditions do carry some information about size. It is small, and a change based on these figures would need days after 17 December 2026 for an honest test.

The original calibration is in [results.md](../research/opportunity_scanner/results.md).

## Limits

- Whole days are quiet or active together, and the scanner can't foresee which. On the quietest third of days 7.5% of moves were big, on the most active 21.9%.
- It doesn't know news, results days or events.
- A big move is measured against the stock's own usual move, which can be small: "big" for a quiet stock may be 0.5%.
- Knowing the size doesn't earn anything by itself. The one directional rule tested with these conditions failed ([research](../research/README.md)).
- A stock isn't judged without about 165 days of history, with a missing candle today, or after a gap of 20% or more.
