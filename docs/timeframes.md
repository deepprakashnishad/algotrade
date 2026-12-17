# Trading profiles and logical timeframes

## Logical roles

Strategies never name candles. They name roles, and the profile in the config decides which candle each role is:

- `TREND`: primary market direction
- `PULLBACK`: intermediate trend/pullback analysis
- `EXECUTION`: entry confirmation and candle-based exit decisions

A strategy can use all three or only some of them (`roles = ("EXECUTION",)`). Strategies receive completed candles through these roles. Live tick data remains available for order execution and protective-stop management.

## Built-in profiles

| Profile | TREND | PULLBACK | EXECUTION | Overnight | Live |
|---|---|---|---|---|---|
| scalping | 15m | 5m | 2m | No | Enabled |
| intraday | 60m | 15m | 5m | No | Enabled |
| swing | 1d | 1h | 15m | Yes | Disabled |
| long-term | 1M | 1w | 1d | Yes | Disabled |

Durations can be configured as minute strings (`2m`, `15m`, `60m`), hours (`1h`), days (`1d`), weeks (`1w`), or calendar months (`1M`). TREND must be longer than PULLBACK and PULLBACK must be longer than EXECUTION.

## Configuration

The four profiles always exist. A `[trading_profiles.<name>]` table changes only the keys it contains:

```toml
[trading_profiles.swing]
execution = "30m"
last_entry = "14:00"
```

Each strategy chooses the profiles it runs on:

```toml
[[strategies]]
name = "mtf_adx_pullback"
class = "algotrade.strategies.mtf_adx:MtfAdxPullbackStrategy"

[strategies.params]
profiles = ["scalping", "swing"]      # or profile = "scalping", which is the default
```

Each profile runs as its own instance, with its own candles, setups and positions. Instances are named `<strategy>:<profile>`, for example `mtf_adx_pullback:swing`. Candle subscriptions are shared. Two instances can't hold the same stock at the same time: one position per stock applies to the whole app, and the first signal wins.

`first_entry` and `last_entry` come from the strategy's own params if set there, otherwise from the profile. `[session]` applies on top.

### Strategies that use one timeframe

A strategy with a single role uses that role's candle from the profile, unless the config picks another:

```toml
[strategies.params]
profile = "intraday"
timeframe = "10m"                     # one candle
# timeframes = ["5m", "15m"]          # the same strategy on several candles
# timeframes = { intraday = ["5m", "15m"], swing = "1h" }   # different per profile
```

Every combination is a separate instance, for example `my_strategy:intraday:5m` and `my_strategy:intraday:15m`. `strategies/template.py` has an example of both kinds of strategy.

The app refuses to start when:

- `timeframe` is set for a strategy that uses several roles. Change its profile instead.
- scalping or intraday is given a daily or longer candle.
- Kite has no history for the candle (7m, for example).
- the strategy has fixed candles instead of roles.

## History

Every timeframe is fetched from Kite at its own interval, so a 15m or 1d role is never limited by how far back 1-minute data reaches. Longer ranges are split into several requests. Limits per request (checked against the live API on 2026-12-17):

| Interval | Days per request |
|---|---|
| 1m, 2m | 60 |
| 3m, 4m, 5m, 10m | 100 |
| 15m, 30m | 200 |
| 60m, 2h, 3h, 4h | 400 |
| 1d, 1w | 2000 |

There is no monthly interval, so monthly candles are built from daily ones. Weekly candles start on the request's first day, so requests are aligned to Mondays.

At startup and before a replay, enough history is loaded for each role to reach its indicator minimum (`min_candles_2m` = EXECUTION, `min_candles_5m` = PULLBACK, `min_candles_15m` = TREND). For example, swing loads about 100 days of daily candles, and long-term needs 60 completed months. A stock listed more recently than that never becomes ready for long-term. `warmup_days` is a lower bound.

A daily, weekly or monthly candle completes at 15:30 on its last weekday. A holiday on that day does not matter: the candle is complete before the next session. When the app starts in the middle of one, the part already traded is loaded from history.

## Overnight holding

| Profile | Product | Replay and paper | Live |
|---|---|---|---|
| scalping, intraday | MIS | squared off every day at `square_off` | squared off every day at `square_off` |
| swing, long-term | CNC | held until the stop, the target or the strategy exits | refused at startup |

- Scalping and intraday can't be configured to hold overnight: the app refuses the config.
- Only bought NSE or BSE shares can be held overnight.
- The kill switch (daily loss limit) closes everything, including overnight positions.
- The daily loss limit counts only today's change of an overnight position. The journal has the result of the whole trade.
- Outside market hours nothing is decided or sent. Prices from the pre-open auction are ignored. Orders expire at 15:30, as they do at the exchange, and the stop is placed again with the first price of the next day. If the market opens below the stop, the position is sold at the market.
- An exit decided when the 15:30 candle closes is carried out at the next open.
- Open trades are saved in `data/`. After a restart the app resumes them with their stop, target and trade state, including the virtual trades of shadow variants.
- Delivery charges (`delivery_*` in `[charges]`) apply when a trade closes on a later day than it opened.

**Why live is refused.** Holding shares for real needs three things the app doesn't have: the Kite holdings API (bought shares leave the positions list the next day), approval at the depository to sell them, and a GTT stop, because a normal SL order expires every evening. Without these the position would have no protective stop at the broker overnight.

**Paper stops need the app.** A simulated stop works only while the app is running. If it isn't, the position is checked at the first price after the next start.

## Long-term: entries with daily candles

The entry rules say that the candle right after the setup candle triggers the trade. With daily candles this becomes:

1. A setup is found when a daily candle closes at 15:30. This is after `last_entry`, so the entry window isn't checked then.
2. By default it can trigger only on the next trading day, and only between `first_entry` and `last_entry` of that day.
3. If the price reaches the setup low earlier that day, the setup is dropped, also when the app wasn't running at that moment.
4. If the app was off when the daily candle closed, the setup is found at the next start. A saved setup is dropped if the app missed more than one daily candle.

These are the defaults. `setup_valid_candles`, `setup_low_invalidates`, `first_entry` and `last_entry` change them, for long-term only if you put them in `[strategies.params.per_profile.long-term]`. With `setup_valid_candles = 5`, the setup can trigger on any of the next five trading days, and a crossing outside the entry window is ignored instead of ending it. See [strategy.md](strategy.md#entry-rule-settings).

## Replay

```powershell
python -m algotrade replay --from 2026-12-01 --to 2026-12-15 --profile scalping
python -m algotrade replay --from 2026-01-01 --to 2026-12-15 --profile swing
python -m algotrade replay --from 2024-01-01 --to 2026-12-15 --profile long-term
python -m algotrade replay --from 2026-09-01 --to 2026-12-15 --strategy my_strategy --timeframe 15m
```

For strategies other than MTF_ADX_PULLBACK see [adding-a-strategy.md](adding-a-strategy.md).

## Limitations

- Swing and long-term run in paper mode and replay only (see above).
- Replay with execution candles of 5m or longer sees only each bar's open, high, low and close. With daily execution, 15m bars time the entries and exits. `CONFIRM_AND_RETEST` (E2) orders live 240 s, less than one such bar, so E2 never fills there. Filter H has no trigger-candle volume, so V7 doesn't trade on live breaks.
- VWAP restarts every day, so filter E, and the variants V4 and V10 that use it, don't trade with daily execution.
- Splits, bonuses and dividends aren't handled. Kite adjusts its history, but a saved entry price and stop stay as they were. Close such a position before the ex-date.
- `max_holding_seconds` in a profile is stored but not enforced.
- `trade_limit` counts trades per stock, not per profile.
