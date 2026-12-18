# Adding a strategy

Any class built on `Strategy` can be paper traded, replayed, journalled and reported without extra code. `strategies/template.py` is the starting point.

## Steps

1. Copy the template, for example to `strategies/breakout.py`. Name the `roles` it uses, give `history_candles` and write `on_candle` (or `on_tick` with `tick_based = True`). Return `ctx.signal(...)`; never place orders.
2. Add it to `config.toml`:

   ```toml
   [[strategies]]
   name = "breakout"                      # also its name in the journal and the reports
   class = "strategies.breakout:Breakout"
   symbols = ["NSE:RELIANCE", "NSE:INFY"]
   [strategies.params]
   profiles = ["intraday", "swing"]
   ```

3. Replay it, then paper trade it:

   ```bash
   python -m algotrade replay --strategy breakout --profile intraday --from 2026-09-01 --to 2026-12-15
   python -m algotrade run
   ```

4. Change `version` in the class whenever the rules change. Every trade is stored with it.

Keep `name` the same once there are trades: the journal and reports group by it.

## One replay, one combination

A replay runs one strategy on one profile and one set of candles. `--strategy` defaults to the first one in the config, and `--profile` to the strategy's first profile. If the config gives the strategy several timeframes on that profile, choose one with `--timeframe 15m`. `--timeframe` can also name a candle that isn't in the config, if the strategy uses a single role.

## How a replay fills trades

The strategy runs unchanged, and sees only candles that were complete at that moment, plus the forming one through `ctx.forming`.

| Situation | What the replay does |
|---|---|
| Signal at a candle close | fills at the next bar's open, plus `paper.slippage_ticks` |
| Signal from `on_tick` | fills at that tick. There are two ticks per bar, its open and its close, plus one at each price named by `breakout_levels`. |
| Both breakout levels in one bar | the one nearer the open comes first |
| Entry and stop in one bar, entry between open and close | the stop counts, and the trade is marked `ambiguous` |
| Limit entry | fills at the limit when the bar reaches it and the order is still valid at the end of the bar. With `limit_through_ticks=1` in `ctx.signal`, the bar must trade one tick beyond it. |
| `max_price` / `min_price` in `ctx.signal` | no fill when the price is beyond `max_price` (farther from the stop) or short of `min_price` (nearer the stop); counted as not filled. Paper trading refuses the same entries. |
| `ctx.exit` at a candle close | fills at the next bar's open |
| Stop and target in one bar | the stop counts, and the trade is marked `ambiguous` |
| Price opens beyond the stop | fills at that open, not at the stop |
| Trailing stop | a move counts from the next bar |
| Square-off | scalping and intraday close the same day; swing and long-term hold overnight with delivery charges |
| Data ends | open trades close at the last price as `END_OF_DATA` |

An error in the strategy stops the replay. Signals that didn't become trades are counted by reason in `run.json` (`signals`, `not_traded`), in the terminal and on the Replay page.

## What a replay can't tell you

- **Account limits aren't applied.** Each stock is judged on its own: open positions, trades per day, daily loss, exposure and cooldown don't block entries as they do in paper trading. Expect more trades than in paper.
- **Few ticks per bar.** A tick strategy doesn't see the path between a bar's open and close, except at the prices it names in `breakout_levels`. Use 1-minute bars for it (`replay_bar = 1`).
- **No options as the traded instrument.** There is no option history; such entries are counted as not traded. Paper trading them works and is journalled.
- **An index can't be bought.** `--index-points` follows one anyway, as one unit without charges, to judge its signals. The result is in points, is labelled so everywhere, and isn't one anybody could have had.
- **No bid/ask or depth.**

## Optional hooks

| On the strategy | For |
|---|---|
| `choose_timeframes(profile, params, timeframe)` | choosing the candle of each role from the strategy's own settings |
| `breakout_levels(ctx, token)` | the prices an entry waits for, so that a replay acts when a bar crosses them instead of at its close |
| `replay_bar = 1` | replaying on 1-minute bars whatever the strategy's candles are |
| `longest_replay_bar(profile)` | replaying on bars no longer than this, when that depends on the profile |
| `research_variants(sessions)` | named sets of params that `replay --variants` compares on the same data |
| `research_report(runs, folders, market, out)` | the comparison written after them (`strategies/trend_pullback/research.py` is an example) |
| `single_timeframe = True` | several roles that normally share one candle: the Replay page then offers a list of candles |
| `ctx.select_option(...)`, `ctx.watch(...)` | choosing an option contract, and following its price before any order |
| `record_setup(...)` on `runtime["journal"]`, kept in `configure_runtime` | setups the dashboard can draw, with `candles` in the details (`strategies/traffic_light.py` shows the format) |

Two config entries may use the same class. If the class has a fixed `journal_id`, their trades are stored under that one id and are told apart by stock, profile and candles only.

Limiting entries to a part of the day needs no code in the strategy: set `allowed_sessions` in the config ([market-sessions.md](market-sessions.md)). Don't hardcode session times.

## Strategies on daily candles

A daily candle closes at 15:30, outside every entry window, so a signal returned for it is dropped, live and in replay (counted as `outside the strategy's entry window`). Set `tick_based = True` and act in `on_tick` on the next day, using the last completed candle:

```python
def on_tick(self, ctx, tick):
    last = ctx.candles(tick.token, "EXECUTION")[-1]   # yesterday's candle
```

An exit can be requested at 15:30; it fills at the next open.

## Journal

Trades go to `data/strategy.sqlite`, the same file as MTF_ADX_PULLBACK, with `variant = V0`, the strategy's name in `strategy_id`, `direction` (`BUY` or `SELL`), profile, candles, stops, R, MFE/MAE, charges, slippage, the signal's `reason` and any extra values passed to `ctx.signal(...)`. For an option traded on its underlying's stop, R is empty, because the risk in rupees isn't known.

Reports and the Performance page list strategies separately (`by_strategy.csv`). Variants are compared only within one strategy.

A strategy that sets `own_journal = True` writes its own rows and has its own replay. Only MTF_ADX_PULLBACK does, because of its shadow variants.
