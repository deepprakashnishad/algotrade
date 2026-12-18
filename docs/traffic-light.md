# Traffic Light (Power of Stocks)

ID `traffic-light`, class `algotrade.strategies.traffic_light:TrafficLightStrategy`. Price action, range breakout. Paper and replay only: the shipped settings never place real orders.

Nothing on this page says the strategy makes money. The baseline results are in [traffic-light-baseline.md](traffic-light-baseline.md).

## Sources, and what could be checked

| Source | What was readable |
|---|---|
| [Video by POWER OF STOCKS](https://www.youtube.com/watch?v=djC2hSdNo74), 25 March 2023, 26 minutes | Title and description only. The description has no rules, and the caption track came back empty. |
| [Thread on rattibha](https://en.rattibha.com/thread/1652182219392270336) | Nothing: the site refused the request (403). |
| [TradingView script by The_Stock_Yogi](https://in.tradingview.com/script/CzrYjKOp-Traffic-Light-Strategy-Power-of-stocks/) | The publisher's description. A third party's reading, not authoritative. |

**So no rule here was verified against the original author.** "Original rule" below means: stated as original in the owner's specification. Please check those rows against the video.

## Rules

| # | Rule | Class | Support |
|---|---|---|---|
| 1 | Green candle: close above open. Red: close below open. | Original rule | Specification |
| 2 | Setup: two consecutive completed candles of opposite colour, in either order | Original rule | Specification, TradingView |
| 3 | Range: highest high and lowest low of those two candles | Original rule | Specification, TradingView |
| 4 | Break above the range buys, break below sells. Colour order doesn't matter. | Original rule | Specification, TradingView |
| 5 | Stop at the other end of the range | Original rule | Specification |
| 6 | Target 1:2. 1:1 also described for scalping. | Original rule | Specification; TradingView defaults to 1:2 |
| 7 | 1, 5 or 15 minute candles | Original rule | Specification, TradingView |
| 8 | Skip the 09:15 candle on 1-minute charts | Original rule | Specification, TradingView (as an option) |
| 9 | Stop for the day after three stop-losses in a row | Original rule | Specification only |
| 10 | After two trades on 1 minute, continue on 5 minutes | Original rule | Specification only. Off by default. |
| 11 | Option buying: CE on a bullish signal, PE on a bearish one, entered on the premium's own setup | Original rule | Specification only |
| 12 | Enter the moment the price breaks the range, without waiting for a close | Assumption | Specification's baseline. **The TradingView script waits for a close.** |
| 13 | A doji (open equals close) has no colour and can't be part of a pair | Assumption | |
| 14 | "Breaks" means trading at least one tick beyond the range, plus `breakout_buffer` | Assumption | |
| 15 | The first setup stays until it breaks or expires; later pairs are ignored | Assumption | `setup_replacement_policy` |
| 16 | A setup is used once. A break that can't be traded (too early, stop too far) uses it up as well. | Assumption | Avoids chasing |
| 17 | After a trade, the next pair must complete after that trade closed | Assumption | |
| 18 | Both candles belong to the same day and no candle is missing between them | Assumption | |
| 19 | Waiting setups end when the entry window closes; nothing carries over to the next day | Assumption | |
| 20 | A missing candle in the live feed cancels the waiting setup: the break may have been missed | Assumption | |
| 21 | Option buying: the timing between the two charts (see below) | Assumption | |
| 22 | Entry on a candle close, targets above 1:2, trend filter, limits in ATR, other timeframe combinations | Experimental | Off by default |

## Open questions for the owner

1. **Intrabar or close?** Rows 12 and the TradingView script disagree. Both are implemented; intrabar is the baseline.
2. **First setup or latest?** Row 15 is a guess. `replace` is available.
3. **The "100 points" limit.** The specification calls it a maximum stop, TradingView a maximum range width on Nifty. In this strategy the two differ only by the buffer and slippage. Both limits exist; neither is set by default, because 100 points means nothing for a ₹1,300 share.
4. **How the premium chart follows the underlying** (row 21).

## Lifecycle

`SEARCHING` → `SETUP_IDENTIFIED` → `WAITING_FOR_BREAKOUT` → `POSITION_OPEN` → `POSITION_CLOSED` → `SEARCHING` or `DAILY_LOCKED`

Counters, limits and states are kept per stock and reset every day. One position per stock; opening it removes the other side's trigger. No averaging and no reversal. After a restart during the day, today's trades and losses are read back from the journal, and the strategy waits for a new pair.

## Prices

The stop is the far end of the range. Risk and target are measured from the **actual fill**, so a fill beyond the trigger (gap, slippage) makes the risk larger and moves the target. A gap over the trigger fills at the opening price, never at the trigger.

Live, the entry is a marketable limit order sent on the first tick beyond the range, followed by a broker-side stop order, like every other strategy here.

### Replay

Each bar is one minute whatever the setup candle is, and has a known open, high, low and close but no known order. Rules, always against the trade:

| Bar | Result |
|---|---|
| Opens beyond a trigger | fills at the open |
| Reaches one trigger | fills at the trigger, plus slippage |
| Reaches both triggers | fills at the one nearer the open, then stops out at the other. Either order gives this loss. Marked `ambiguous`. |
| Entry bar also reaches the stop | stopped out, marked `ambiguous`: the low may have come before the entry |
| Reaches stop and target | stop, marked `ambiguous` |

## Timeframes

| Role | Meaning here |
|---|---|
| `TREND` | only used, and only loaded, when `trend_filter_enabled = true` |
| `PULLBACK` | the setup candles |
| `EXECUTION` | the candle whose close confirms a break in `candle_close` mode |

Default: the profile's own candles. `timeframe = "5m"` (or `timeframes`, or `--timeframe`) sets setup and execution to the same candle, which is the baseline. `setup_timeframe`, `execution_timeframe` and `trend_timeframe` set them one by one. Other strategies and the profiles aren't changed.

| Use | Settings | Status |
|---|---|---|
| Scalping | profile `scalping`, `timeframe = "1m"` | baseline |
| Intraday | profile `intraday`, `timeframe = "5m"` | baseline |
| Intraday, slow | profile `intraday`, `timeframe = "15m"` | baseline |
| Intraday, three roles | trend 15m, setup 5m, execution 1m | experimental |
| Intraday, slower | trend 1h, setup 15m, execution 5m | experimental |
| Swing | trend 1d, setup 1h, execution 15m | experimental. Shorts are refused: shares can't be held short overnight. |

Setup candles must be shorter than a day. `long-term` therefore needs its own `setup_timeframe` and `execution_timeframe`.

## Settings

Under `[strategies.params]`. An unknown name is refused at start.

| Setting | Default | |
|---|---|---|
| `enabled` | `true` | `false` shows setups and takes no entries |
| `setup_timeframe`, `execution_timeframe` | profile | see above |
| `breakout_confirmation` | `"intrabar"` | or `"candle_close"` (experimental) |
| `breakout_buffer` | 0 | a limit table in points or percent |
| `risk_reward_ratio` | 2.0 | 1, 1.5, 2, 3 and 4 are the values to study |
| `ignore_opening_candle` | `"auto"` | auto: skipped on 1m, used on longer candles |
| `setup_replacement_policy` | `"keep_first"` | or `"replace"` |
| `setup_expiry_candles` | 0 | setup candles a setup stays valid; 0: until the entry window closes |
| `minimum_range`, `maximum_range` | none | limit tables, on the range |
| `maximum_stop_loss` | none | limit table, on the distance from the entry price to the stop |
| `max_trades_per_day` | 1 | 0: no limit |
| `max_consecutive_losses` | 3 | 0: no limit |
| `max_losses_per_day` | 0 | 0: no limit |
| `max_daily_loss` | 0 | rupees net per stock; 0: no limit |
| `quantity` | none | shares, or lots for options. Default: the instrument's. |
| `setup_start_time` | none | candles before this time are ignored |
| `entry_start_time`, `entry_end_time` | profile | for an afternoon session, set this and `setup_start_time` |
| `timeframe_fallback_enabled` | `false` | row 10 |
| `fallback_after_trades`, `fallback_setup_timeframe` | 2, `"5m"` | |
| `execution_mode` | `"direct"` | or `"option_buying"` |
| `option_strike_selection` | 0 | 0 at the money, +1 one strike in, −1 one strike out |
| `option_sync_candles` | 5 | see below |
| `trend_filter_enabled`, `trend_timeframe`, `trend_sma_period` | `false`, profile, 20 | experimental |
| `per_symbol."NSE:XYZ"` | none | limits and `quantity` for one instrument |

A **limit table** has one of `points`, `percent` (of the price), `money` (rupees for the whole quantity) or `atr` (multiples of the average range of the 14 candles before the pair, experimental), for example `maximum_range = { percent = 0.5 }`.

These settings can only narrow what `[risk]` and `[session]` allow. The square-off time is `session.square_off` for every strategy, so there is no separate setting. In paper trading the account limits apply on top; a replay applies only the settings above.

**Fallback.** The switch happens when a trade closes and the count is reached, so the strategy is flat. A waiting setup is dropped. The first eligible 5-minute pair is the first one whose second candle completes after the switch. The change lasts until the end of the day and affects this strategy on this stock only.

**Trend filter.** The owner's specification has no trend rule, so this one is a placeholder: longs only if the last completed trend candle closed above its simple average, shorts only below.

## Option buying

1. The underlying makes a setup and breaks it, as above.
2. Break up: buy a CE. Break down: buy a PE. The strike comes from the existing option chain, at the moment of the break.
3. On the premium chart of that contract, wait for a Traffic Light pair that was **completely observed after the break**.
4. Buy when the premium breaks above that range. Stop: the range's low. Target: risk × reward, all in premium prices. Never sells options.
5. Give up if the premium hasn't broken out within `option_sync_candles` setup candles, or the entry window closes. If the premium falls below its range first, wait for another pair.

Step 3 and the five candles are assumptions. They use only prices seen after the signal, so there is no look-ahead.

It needs an `[[instruments]]` entry with `options_name`. **It can't be backtested here**: Kite has no prices of expired contracts, so a replay rejects every option entry with that reason. Paper trading is the only way to test it.

## What is recorded

Every setup that ended goes into the `setups` table of the journal (`variant` is the strategy's instance name, `setup_start` the moment the pair completed): range, candles, outcome, reason, and its events with times. A trade's `details.signal.setup` names its setup. The same events go to the log.

`SETUP_DETECTED` `SETUP_REJECTED` `SETUP_REPLACED` `SETUP_EXPIRED` `BREAKOUT_DETECTED` `ENTRY_TRIGGERED` `ENTRY_REJECTED` `STOP_LOSS_HIT` `TARGET_HIT` `SESSION_EXIT` `POSITION_CLOSED` `TIMEFRAME_SWITCHED` `DAILY_LIMIT_REACHED`

The dashboard draws any setup or trade with its two candles, range, entry, stop, target and exit (Replay page, "Setups", and the trade details), and shows the current state per stock on the Live page.

## How it fits in

| Need | Reused | Added |
|---|---|---|
| Strategy, timeframes, several instances | `Strategy`, profiles, `instances.py` | a strategy may choose its own candles (`choose_timeframes`) |
| Fills between open and close in a replay | `strategy_replay.py` | a strategy may name the prices it waits for (`breakout_levels`); only then does the replay act on them |
| Stops, targets, risk, orders | `StructureStop`, `Target`, `RiskManager`, execution engine | nothing |
| Option contracts | `OptionChain.select` | `ctx.select_option`, `ctx.watch` |
| Journal | `trades`, `setups` | nothing |
| Index signals without a tradable index | | `--index-points` in a replay: one unit, no charges, labelled |

Strategy Lab, later: every setting above can be varied from the config without code. Volume, VWAP and market-regime filters are not implemented.
