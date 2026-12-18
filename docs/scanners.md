# Scanners and pipelines

A **scanner** is one filter with your settings, such as "turnover at least ₹200 crore a day". A **pipeline** runs the scanners you select one after the other, and each sees only the stocks that passed the ones before.

The result is a list of stocks that match. It isn't a signal, places no order, and the trading loop doesn't use it. No scanner or pipeline has been tested for profit.

## Use

On the dashboard's **Scanners** page:

1. **New scanner:** choose what it looks at, set the limits, name it and save.
2. **Add to pipeline** for each one you want, and change the order if you like.
3. Choose the stocks to start with: all F&O stocks, your watchlist, the 36 large stocks of the study, or your own list (at most 60).
4. **Run pipeline.** It can run without being saved; save it under a name to use it again.

The result shows the stocks left with their values, how many each scanner left, and which stocks each one dropped and why.

**Day and time:** a pipeline runs on the latest day unless you choose one. Choose a time as well (09:30 to 15:30) to see the day as it was then: every timeframe gets only the candles that had ended by that minute, the price is the close of the latest of them, and the result says "Prices until" that time. This works for today too, at a time that has passed. A run at a chosen time is treated like a past day: no live quotes, no candle still forming, so no provisional signals. Without a time, a past day is seen at 15:30 and today as it is now. Before 09:30 no 15-minute candle has ended, so earlier times are refused.

```bash
python -m algotrade pipeline                                   # list the saved pipelines
python -m algotrade pipeline --name "Strong and busy"          # run one
python -m algotrade pipeline --name "Strong and busy" --date 2026-12-16
python -m algotrade pipeline --name "Strong and busy" --date 2026-12-16 --time 11:07   # as it was at 11:07
```

## Kinds

| Kind | Measures |
|---|---|
| Liquidity | traded value, volume, price, F&O and bid-ask spread in one, see [below](#liquidity) |
| Consolidation Opportunity Scanner | a daily range of 8 to 30 sessions and a fresh breakout, breakdown or liquidity sweep of it, with estimated volume pressure inside the range, see [below](#consolidation-opportunity-scanner) |
| Price | the last price |
| Turnover | average value traded per day |
| Change today | last price against the last close |
| Gap at the open | first price of the day against the last close |
| Relative volume | volume since the open against the average until the same time of day |
| Moving average ¹ | last price above or below the average close |
| RSI ¹ | of the closes |
| Trend strength (ADX) ¹ | says nothing about up or down |
| Average range (ATR) ¹ | average true range as a share of the price |
| Near a high or low ¹ | distance from the highest or lowest price of the earlier candles; a breakout counts as near |
| Narrow range (NR4, NR7) ¹ | range of the last completed candle against the narrowest of the candles before it |
| Inside day or candle ¹ | whether the last completed candle stayed within the one before |
| Wide range day or candle ¹ | range of the last completed candle against the average of the candles before it |
| Moving average slope ¹ | change of the average close, in % |
| ADX slope ¹ | change of the ADX, in points |
| Gap kept | share of the opening gap that is left; 100% at the open, 0% back at the last close. It doesn't tell if the gap was closed in between |
| Volatility expansion | today's range so far against the usual one until the same time |
| Breakout of earlier candles ¹ | last price above the highest high or below the lowest low of the candles before the current one |
| Opening range breakout | last price above the high or below the low of the first 15, 30, 45… minutes |
| Failed breakout | +1 if the price fell below the low of the days before and a candle of today soon closed back above it, -1 for the same at the high, otherwise 0. Candles of 2, 5, 15 or 30 minutes or 1 hour, completed ones |
| Market structure | the last two confirmed swing highs and lows: +1 both higher, -1 both lower, 0 mixed or equal. Weekly, daily, 4-hour, 1-hour, 30-, 15-, 5- or 2-minute candles |
| Wave pullback | how much of the last confirmed impulse was given back (depth, in %), or its speed or volume per candle against the impulse. See below |
| Keep the top | ranks the stocks still in by turnover, relative volume, gain, fall, daily range (ATR) or the order of the liquidity scanner, and keeps the first ones |

¹ **On any timeframe:** these have a Timeframe setting: 2, 5, 15 or 30 minutes, 1 or 4 hours, Daily (the default) or Weekly, fetched from Kite at that interval as for the [consolidation scanner](#timeframes). Their counts are candles of that timeframe ("days" on daily; the setting is still called `days`, so saved scanners stay daily and unchanged). Only completed candles count. A level (near a high or low, breakout of earlier candles) is of the candles before the one the last price belongs to, as it is of the days before today on daily candles. Price, change today, the gap, relative volume, volatility expansion, gap kept and the opening range are about the trading day itself and have no timeframe; turnover and liquidity are per day.

**Wave pullback:** the impulse is the last move between two confirmed swings, up to a higher high from a higher low, or the mirror image. The candle of its extreme belongs to the impulse; the pullback runs from the next candle to its own extreme so far. Both speed and volume use these candles. There is no setup once a completed candle goes beyond either end of the impulse. A small, slow or quiet pullback doesn't mean that the trend goes on.

The chance of a big move was a kind until the [Opportunity Scanner](opportunity-scanner.md) was archived.

The order changes the result only with "Keep the top": the top 20 by turnover and then a price limit is not the same as a price limit and then the top 20.

## Liquidity

Keeps the stocks that trade enough to get in and out, usually as the first scanner of a pipeline. It says nothing about up or down, and there is no combined score. The limits are the specified defaults; they were not optimized.

| Setting | Default | |
|---|---|---|
| `min_avg_daily_traded_value_crore` | 50 | average of close × volume per day |
| `min_avg_daily_volume` | 100000 | shares a day |
| `min_price` | 100 | the last price at the moment of the run |
| `max_bid_ask_spread_bps` | empty | (ask - bid) / middle × 10,000 |
| `fno_only` | on | only stocks that have futures and options |
| `lookback_days` | 20 | trading days to average, 2 to 250 |
| `rank_by`, `rank_order` | `avg_traded_value`, `descending` | also `avg_volume`, `price`, `spread_bps`; stocks without the value come last |

- **Filters:** an empty limit is off. A value exactly on a limit passes. Every reason for a rejection is listed.
- **Top stocks:** put "Keep the top" after it, ranked by "Order of the liquidity scanner".
- **Days:** only days that were over, so today counts from 15:30 on. Trading days are those on which NIFTY had a normal session; holidays and Muhurat sessions are left out.
- **Missing data:** all `lookback_days` days must be complete. A missing candle is never counted as zero volume; the stock is rejected with the number of complete days.
- **Splits and bonuses:** Kite adjusts past prices and volumes together, so the traded value stays right. A day that opens below 0.7 or above 1.4 times the last close looks like an unadjusted one, and the stock is rejected instead of averaged.
- **Traded value is an estimate.** Kite has no history of the actual value. From August 2026 its 15-minute candles also leave out the closing auction on many days. Against Kite's daily candles, values over 20 days until 16 December 2026 were 5% too low in the middle and 35% at worst (LICI), never too high. With the default limits that changed no result for any of the 218 F&O stocks, but it can change places in the ranking.
- **Spread:** asked for only if it is limited or ranked by, in one request for all stocks. A quote older than 60 seconds, or without a valid bid and ask, is not used, so outside market hours no stock passes a spread limit.
- **Past days:** which stocks had futures and options then is not known. With "Only F&O stocks" on, none passes; switch it off for a past day. "All F&O stocks" as the start is today's list, which leaves out stocks that have gone since. Spreads of past days don't exist either. All of this is shown as a warning.

```bash
python -m algotrade pipeline --kind liquidity    # default settings, all F&O stocks, without saving anything
```

## Consolidation Opportunity Scanner

Finds stocks that moved sideways and then broke out of the range, broke down, or swept beyond one edge and came back, on the candles of the scanner's timeframe. It is a list to look at, not an entry: it places no orders and isn't part of the trading loop. The defaults are the specified starting points for research; they were not optimized or backtested.

Every setting counts candles of the chosen timeframe: a range of 8 on 15 minutes is 8 completed 15-minute candles. On daily candles a candle is a session, and the screen says sessions. The names of the settings stayed `..._sessions` so that saved scanners keep working; one saved without a timeframe is daily. Each saved scanner has its own timeframe, and a pipeline can hold several with different ones; they share the stock's candles within a run.

| Setting | Default | |
|---|---|---|
| `timeframe` | Daily | 2, 5, 15 or 30 minutes, 1 or 4 hours, Daily or Weekly; see [Timeframes](#timeframes) |
| `min_sessions`, `max_sessions` | 8, 30 | length of the range in completed candles |
| `atr_period` | 14 | Wilder ATR of the same candles; needs 5 times as many candles to settle |
| `max_width_atr` | 4 | (resistance − support) / ATR |
| `max_efficiency` | 0.35 | \|last close − first close\| / sum of \|close changes\|; empty is off |
| `fresh_sessions` | 2 | age of the signal: the candle that holds the moment of the run 0, the one before 1, older is expired |
| `min_close_atr` | 0.05 | a breakout closes beyond the level by more than this |
| `min_sweep_atr` | 0.10 | a sweep goes at least this far beyond the level |
| `reclaim_sessions` | 2 | candles after the first one beyond in which a sweep must close back inside |
| `max_distance_atr` | 0.5 | farthest from the level now; Very near up to 0.25, Near up to 0.5, Moderately extended up to 1, Highly extended beyond |
| `breakout`, `breakdown`, `bullish_sweep`, `bearish_sweep` | on | which signals count |
| `volume_dominance`, `volume_distribution` | on | the volume analysis below |
| `min_dominance`, `alignment` | any | filters on the volume pressure; off by default, so a conflicting signal still passes |
| `require_nr7`, `require_volume`, `volume_ratio` | off, off, 1.5 | the last range candle was an NR7; the confirmation candle traded `volume_ratio` times the average of the 20 candles before it, per minute (per session for days and weeks), breakouts and breakdowns only |
| `provisional` | off | let the unfinished candle make a signal, marked provisional |
| `live_price` | off | use a Kite quote no older than 60 seconds; otherwise the last completed 15-minute candle and its time |
| `sort_by` | distance | distance in ATR, then age, then the symbol; also by range length, volume pressure or confirmation volume |

**Range:** support is the lowest low and resistance the highest high of the window. The longest qualifying window that a session goes beyond decides what that session is: if its close is too near the level for a breakout, it is a breach, and a shorter window with a lower level isn't tried instead. Overlapping windows give one event. Support, resistance and ATR are frozen at the first session beyond; the ATR uses only the sessions before it.

**Signals:**
- *Breakout or breakdown:* a completed close beyond the level by more than `min_close_atr`. The sessions after it are the same event, not new ones. A close back inside invalidates it.
- *Sweep (failed breakdown or breakout):* the price went at least `min_sweep_atr` beyond the level and a completed close came back inside within the first session plus `reclaim_sessions`. The age counts from that close. A breakout that comes back this way becomes a bearish sweep. A later close outside the range invalidates the sweep. Once a sweep has closed back inside, its candles belong to the range again, so a later breakout, or a breakdown below the sweep's low, is a new signal. The candles after a breakout belong to it for as long as it stays valid.
- A move that reaches both edges before it is decided is left out.
- Distance is (price − resistance) / ATR after a breakout and (support − price) / ATR after a breakdown. After a sweep the price must be back inside the range and within `max_distance_atr` of the level it swept.

**Volume pressure is an estimate, not real buying and selling volume.** For each 15-minute candle of the range, pressure = (2 × close − high − low) / (high − low), and a candle without range counts as 0. The score is 100 × Σ(pressure × volume) / Σ volume: above 25 strong bullish, 10 to 25 moderate, −10 to 10 neutral, then moderate and strong bearish. Bullish share = (100 + score) / 2. If a day of the range has missing 15-minute candles, daily candles are used, and the record says so. *Alignment* compares the pressure with the direction of the signal.

**Distribution** splits the range into thirds and puts each candle's volume into the third of its typical price, (high + low + close) / 3. It approximates where volume traded; it is not a volume profile. Rejections count the sessions that reached the outer third and closed back out of it. Absorption is not classified, because no rule for it was specified.

**No look-ahead:** only completed daily sessions are used (today from 15:30 on, unless `provisional`), and a day missing from the calendar stops a range. Each record lists the reasons it failed.

### Timeframes

Timeframes: 2, 5, 15 and 30 minutes, 1 and 4 hours, Daily and Weekly. A run fetches every timeframe its scanners use from Kite at that interval, once per stock however many scanners use it, and NIFTY's candles of the same interval are the calendar (`Download.series` in `algotrade/opportunity_scan.py`, `algotrade/scanners/bars.py`). 15 minutes are the history every run loads anyway. Nothing is built from shorter candles, and a longer candle is never cut up. 1 minute is not offered: Kite keeps 60 days of it at most per request, too little for most settings.

- **Intraday** candles are Kite's, which start at 09:15 (30 minutes: 09:15, 09:45, ...; 1 hour: 09:15, 10:15, ...) and never span two sessions. Where Kite starts 4-hour candles has not been checked against the live API; the scanner takes them as Kite gives them, and times a run moment with no candle forming by 09:15 anchoring; the day's last one ends at 15:30 and may be shorter. On many days of 2026 Kite has no candles from 15:15 on for stocks (NSE's closing session), though NIFTY has them; the stock's day then ends at 15:15, as it does for daily candles, and that is no gap. Muhurat trading is not a session.
- A candle exists where NIFTY has one. A stock without it has a gap there, which stops a range, as a missing day does.
- **Daily** candles are Kite's daily ones, today from 15:30. **Weekly** candles are Kite's, counted from Monday whatever day Kite stamps them with; a week is complete after its Friday's close (one whose Friday is a holiday from the next week).
- **Only what was known at the moment of the run:** a candle counts once it has ended by then: the time chosen, 15:30 of a past day, or the time of a live run. A past day never sees a later candle, and not the week it lies in unless it is the Friday. The candle still forming is used only for provisional signals, and only on a live run.
- **The price** is the close of the latest candle that has ended: a 2- or 5-minute one when the run fetched those, else 15 minutes. Every scanner of the run compares the same price.
- **Age** counts candles of the calendar, never nights, weekends or holidays: 0 is the candle that holds the moment of the run, also while it is forming; after 15:30 the day's last candle.
- **Volume pressure** comes from shorter candles of the range, fetched as well: 5 minutes for 15 minutes, 30 minutes and 1 hour, 15 minutes for 4 hours and daily, 1 hour for weekly, 2 minutes for 5 minutes. 2-minute scanners use their own candles, since nothing shorter is fetched; the record and a warning say so. If one of the shorter candles is missing, the scanner's own candles are used. The formula is the same.
- **How much history:** 2 minutes 60 days, 5 minutes 100, 30 minutes 200, 1 and 4 hours 400, daily 800, weekly 2000; one request each. With the default ATR of 14, weekly needs 70 weeks to settle. 5-minute volume candles go back 100 days, so a 1-hour range longer than that falls back to its own candles.
- **Confirmation volume** is compared per minute, so the shortened closing candle counts at its real length. Intraday, the 20 candles before can lie at other times of day, and the first and last candles of a session usually trade more; nothing corrects for that.

Each record has the timeframe, the timeframe of the volume analysis, the number of candles, start and end times of the range, the time the confirmation candle ended, the age in candles, the time of the price, and whether the signal is confirmed or provisional.

```bash
python -m algotrade pipeline --kind consolidation
```

## Prices

- Scanners with a timeframe use Kite's candles of it (see [Timeframes](#timeframes)); the others are built from completed 15-minute candles. A run in the middle of the day uses the last candle that has ended, the same for every stock.
- Daily values use whole days, so today joins averages, RSI, ADX and ATR only once it is over. An earlier day is looked at as it was at its end.
- Narrow range, inside day, wide range and the two slopes count today only from 15:30 on.
- A day's close is the price of its last candle. The exchange's official close is an average or an auction price and can differ slightly.
- A stock without enough history doesn't pass, and is listed as not judged.

The first run downloads about 19 months of 15-minute history, about five minutes for all F&O stocks (218 in December 2026). It is kept in `data/history-15m/`; later runs need one request per stock, one to two minutes. Every other timeframe a pipeline uses adds one request per stock (Kite allows three a second), kept in `data/history-<timeframe>/` (`history-1d`, `history-5m`, ...). Later runs ask only from the last kept candle on, and not at all when nothing new can have ended: daily and weekly candles before 15:30, or a past day already kept. Intraday timeframes on a live run always ask, for today's candles. A history is loaded again if Kite adjusted a stock's prices for a split or bonus. A pipeline, an opportunity scan and a replay don't run at the same time.

## Saved file

Scanners and pipelines are in `data/scanners.json` (not in git). Copy it to keep a backup. A file that can't be read is never overwritten; the page says so instead.

Only `ScannerStore._read` and `_write` in `algotrade/scanners/store.py` know about the file. To move to a database, replace these two. Results aren't saved; the last one is lost when AlgoTrade restarts.

## A new kind

Add a function to `algotrade/scanners/kinds.py`. The form, the API, saving and the command line pick it up:

```python
@kind("weekly_change", "Change over 5 days", "The last price against the close 5 days earlier.", "%",
      _limits("Lowest change (%)", "Highest change (%)", 2, None),
      lambda p: f"5-day change {_span(p, after='%')}", _inside, _some_limit)
def weekly_change(s: Stock, p: dict):
    bars = s.daily(with_today=False)
    return (s.price / bars[-5][3] - 1) * 100 if len(bars) >= 5 else None
```

A kind with several filters can return a record with its reasons instead of a number, see `records` in `Kind` and `algotrade/scanners/liquidity.py`.

Return `None` if it can't be measured. `Stock` holds only what was known at that moment, so a kind can't look ahead; `test_no_kind_sees_later_candles` checks that for every kind.
