# Market sessions

The trading day is divided into named sessions. You can limit a strategy's **new entries** to some of them, and compare in a replay whether the time of day matters. By default nothing is limited.

| Session | From (included) | To (excluded) |
|---|---|---|
| `opening` | 09:15 | 11:00 |
| `mid` | 11:00 | 12:30 |
| `closing` | 12:30 | 15:30 |

An order at exactly 11:00:00 is in `mid`. `session.first_entry`, `session.last_entry` and the strategy's own entry window still apply, so with the default settings `closing` takes entries only until 14:45.

## Limiting a strategy

```toml
[[strategies]]
name = "traffic_light"
class = "algotrade.strategies.traffic_light:TrafficLightStrategy"
allowed_sessions = ["opening", "closing"]     # beside name, not under params
```

| `allowed_sessions` | Entries |
|---|---|
| missing | in every session, as before sessions existed |
| `["opening"]` | in the opening only |
| `[]` | none |
| `{ intraday = ["opening"], swing = ["closing"] }` | per profile; a profile that isn't named is not limited |

A list covers scalping and intraday. Swing and long-term are limited only if the table names them; a list on a strategy that runs only on those is refused at startup, because it would do nothing.

To change the sessions themselves, list **all** of them; this replaces the default ones:

```toml
[market_sessions]
enabled = true                     # false: no strategy is limited
cancel_unfilled_entries = true     # false: an order already sent may still fill after its session
[market_sessions.sessions.opening]
start = "09:15"
end = "11:00"
[market_sessions.sessions.mid]
start = "11:00"
end = "12:30"
[market_sessions.sessions.closing]
start = "12:30"
end = "15:30"
```

Sessions must lie inside market hours and may not overlap. Gaps are allowed; a time in a gap is called `outside`, and a limited strategy can't enter there. The timezone is always `Asia/Kolkata`.

## What happens when it runs

- The check is made when the order is about to be sent, not when the signal was formed. A setup from 10:58 that triggers at 11:00 is a `mid` entry.
- An entry order still waiting when its session ends is cancelled, unless the next session is allowed too. Shares already bought are kept and managed as usual. The check runs a few times per second, so a fill can still arrive just after the boundary.
- Only entries are affected. Data, indicators, setups, protective stops, targets, exits and the square-off work the same in every session.
- MTF_ADX_PULLBACK's shadow variants follow the same limit as the real one.
- Each trade stores `signal_session`, `entry_session` and `exit_session`. Trades from before this existed keep empty values and appear as "not recorded". Signals refused by the limit are in the journal's `rejected_signals` table with their time, session and reason.

The code is in `market_sessions.py` (times and permission), asked by the order engine and by both replays.

## Comparing sessions

```bash
python -m algotrade replay --strategy traffic_light --from 2025-12-17 --to 2026-12-16 --compare-sessions
```

Or tick **Compare market sessions** on the Replay page. Candles are downloaded once and replayed four times with the same parameters and costs: every session allowed, then each one alone. `allowed_sessions` is ignored for this, a plain replay applies it. Only V0 is compared.

| File in the run folder | |
|---|---|
| `summary.md` | the comparison is added at the end |
| `sessions.json`, `session_comparison.csv` | all figures, also for the in-sample and out-of-sample days |
| `session-<name>/` | trades and reports of each session's own replay |

There are two tables, because they answer different questions:

- **Each session on its own**: what if the strategy traded only then?
- **One replay, trades by entry session**: when did the trades of the normal strategy happen? A strategy with one trade per day that mostly trades early has few `mid` trades here, and those are the days on which nothing happened earlier.

How to read the figures:

- **Net** is after Zerodha charges and slippage. R is the amount risked up to the stop.
- **95% range** is the uncertainty of the average. It treats a day as one observation, because trades of one day move together.
- **Average R ÷ spread of R** is the risk-adjusted figure. It is per trade and not annualised.
- **Net P&L per trading hour** divides by the session's full length, including the hours in which the strategy takes no entries.
- **Total signals** can be much higher for one session alone. A refused signal doesn't use up the daily trade limit, so the strategy keeps giving new ones.
- A session counts as positive only if its whole 95% range is above zero, and as better or worse than the others only if the difference is larger than chance explains. The difference is taken between the replays of one session each, and its range is widened for the number of sessions compared. Under 30 trades nothing is concluded.
- The report describes past days. It never recommends a session, and the most profitable one is not marked.

## Results on real data

Kite history, 2025-12-17 to 2026-12-16 (247 trading days), RELIANCE, HDFCBANK, ICICIBANK and SBIN, 1 share, with charges and 1 tick of slippage each way. The last 30% of days are out of sample. 1.7% of the expected 1-minute candles were missing.

**Traffic Light, intraday, 5-minute candles, at most 1 trade per stock and day**, each session on its own:

| | All | Opening | Mid | Closing |
|---|---|---|---|---|
| Trades | 973 | 922 | 944 | 968 |
| Win rate | 38.6% | 38.3% | 33.8% | 31.8% |
| Gross P&L | ₹141 | ₹133 | −₹134 | −₹272 |
| Costs | ₹1,183 | ₹1,121 | ₹1,147 | ₹1,177 |
| Net P&L | −₹1,042 | −₹988 | −₹1,281 | −₹1,449 |
| Expectancy, net R | −0.25 | −0.26 | −0.50 | −0.59 |
| 95% range | −0.33 to −0.17 | −0.34 to −0.18 | −0.59 to −0.41 | −0.68 to −0.50 |
| Profit factor | 0.72 | 0.72 | 0.52 | 0.44 |
| Max drawdown, R | 254 | 246 | 473 | 572 |
| Out of sample, net R | −0.20 | −0.22 | −0.51 | −0.48 |

Every session loses after costs, in each of four equal periods and out of sample. Per trade the opening is measurably better than the other two (+0.29 R, range +0.17 to +0.41) and closing worse (−0.21 R, −0.34 to −0.09). That doesn't help: with one trade per day nearly all trades (922 of 973) are in the opening anyway, so trading only then gives the same loss per trade as trading all day.

**MTF_ADX_PULLBACK, scalping, V0**: 49 trades in the year, of which 12 in the opening, 13 in mid and 24 in closing when run alone. That is too few to say anything about sessions. All 49 together lost ₹61 after ₹60 of costs.

## Limits

- A replay bar must not contain a session boundary, or nobody could tell which session an entry was in. With 30- or 60-minute candles a comparison or a limited replay therefore uses shorter bars, and its trades can differ slightly from an unlimited replay's.
- MTF_ADX_PULLBACK's signals are counted in the session in which the setup candle closed, its trades in the session of the entry.
- The project has no walk-forward test. The comparison keeps the in-sample and out-of-sample split and adds four equal periods.
- The refused signals of paper trading are in the journal only; the dashboard has no page for them.
- The session times are fixed. Don't search for the best ones on the data you judge the result with.
