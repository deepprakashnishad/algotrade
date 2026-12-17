# MTF_ADX_PULLBACK_V1

BUY-only trend-pullback strategy for NSE cash equity. The rules below are written for the scalping profile: 2m, 5m and 15m stand for the EXECUTION, PULLBACK and TREND candles of whichever profile runs (see [timeframes.md](timeframes.md), which also covers entries with daily candles). The code is in `algotrade/strategies/mtf_adx/`. Direction-specific logic lives in `conditions.BuyRules` (sign = +1), so a `SellRules` can be added later without touching the state machine.

All indicator values come from **completed** candles only. The forming candle is used only for live price, its open (to tell whether the trigger candle is green) and its volume (filter H).

## 1. Mandatory conditions (evaluated on each completed 2-minute candle)

"Current" means the latest completed candle and "previous" the one before it on the same timeframe. Every comparison is strict.

| Code | Condition |
|---|---|
| `2m_sma20_above_sma200` | 2m SMA20 > 2m SMA200 |
| `2m_sma20_rising` | 2m SMA20 current > previous |
| `2m_adx_above_min` | 2m ADX > 20 (`adx_min_2m`) |
| `2m_adx_rising` | 2m ADX current > previous |
| `2m_plus_di_rising` | 2m +DI current > previous |
| `2m_minus_di_falling` | 2m −DI current < previous |
| `5m_adx_rising` | latest completed 5m ADX > the 5m candle before it |
| `15m_plus_di_above_minus_di` | latest completed 15m +DI > 15m −DI |

If any indicator isn't ready (warm-up incomplete, `None` values) the result is `indicators_ready = false` and nothing trades. The same conditions are re-checked at the moment of entry.

## 2. Setup candle

The latest completed 2m candle is a setup when:
1. it is bearish (close < open),
2. all mandatory conditions pass on that same candle close,
3. the time is inside the entry window (`first_entry` 09:30 ≤ now < `last_entry` 14:45),
4. **SMA proximity:** the distance from SMA20 to the candle's range (0 if SMA20 is between low and high, otherwise the gap to the nearer end) is ≤ 0.5 × ATR14 (`proximity_max_atr`). This is waived when 15m ADX > 30 (`strong_trend_adx_15m`, the strong-trend exception),
5. the stock has no open position, pending entry or active setup in that variant, and the data for the stock isn't degraded (gap waiting for backfill, stale).

Stored with the setup: OHLCV, range, body, SMA20/SMA200/ADX/DI/ATR/VWAP of the setup candle, all mandatory condition values, the proximity result, trigger price = setup **open**, and stop = setup **low − `stop_buffer_ticks` × tick** (1 tick by default), rounded to the tick.

## 3. Entry modes

### LIVE_BREAK (baseline, used for real trades)

During the **immediately following** 2m candle (the trigger candle), on live ticks:
- enter when the price crosses up through the trigger (previous seen price ≤ trigger < current price) **and** the trigger candle is green at that moment (price > trigger candle open),
- a crossing while the trigger candle is red is ignored, and the setup keeps waiting for the next crossing,
- at the crossing: mandatory conditions, data freshness, entry window, position/quota checks, slippage limit and enabled filters are re-checked, then the order goes to the risk engine.

**Slippage guard:** the order carries a maximum price of trigger + min(`max_entry_slippage_ticks` (10) × tick, `max_entry_slippage_r` (0.3) × initial risk), rounded down to the tick. A decision price already beyond that is rejected as `ENTRY_TOO_EXTENDED`.

The setup is **invalidated** (never reused) when any of these happens first: the price trades at or below the setup low (`SETUP_LOW_BREACHED`), the trigger candle closes without an entry (`NEXT_CANDLE_CLOSED_WITHOUT_ENTRY`), the trend fails at the crossing (`TREND_CONDITIONS_INVALID:<codes>`), data goes stale or has a gap (`STALE_DATA`, `DATA_GAP`), the window ends (`ENTRY_WINDOW_ENDED`), a risk/execution check refuses the order (`RISK_OR_EXECUTION:<reason>`), a position already exists (`POSITION_EXISTS`), or the stock is not allowed to trade for real (`STOCK_DISABLED`, `REVIEW_PENDING`, `TESTING_QUOTA_COMPLETE`). Any entry attempt consumes the setup, so a second crossing cannot create a second order.

### Entry rule settings

The defaults are the rules above. They can be changed for the whole strategy or per profile (`per_profile`, see [config.md](config.md)), and they apply to the real variant and every shadow variant of that profile:

| Setting | Default | Effect |
|---|---|---|
| `setup_valid_candles` | 1 | how many candles after the setup candle may trigger the entry. With intraday candles a setup also ends with the day. With daily candles these are trading days. |
| `setup_low_invalidates` | true | `false`: the setup survives when the price reaches its low. The stop doesn't change. |
| `first_entry` / `last_entry` | from the profile | entry window |

- While a setup is waiting, newer setup candles of that stock are ignored.
- After more than one candle, an expired setup is logged as `VALID_CANDLES_PASSED`.
- `CLOSE_CONFIRMATION` and `CONFIRM_AND_RETEST` may confirm on any valid candle. That candle's low must always be above the setup low.
- In replay with `setup_low_invalidates = false`, a bar that touches both the trigger and the stop counts as a loss.
- Every trade stores the settings it was entered with (`details.entry_rules`), and every replay stores its own (`entry_rules` in `run.json`).

### CLOSE_CONFIRMATION (shadow E1)

The trigger candle must close green, above the trigger, with its low above the setup low. Entry is then at the next available price (first tick of the next candle), with the same slippage guard measured from the confirmation close.

### CONFIRM_AND_RETEST (shadow E2)

Same confirmation, then a passive limit order at the setup open. It fills only if the price trades back to the limit, expires after `retest_expiry_s` (240 s), and is cancelled if the setup low is breached first.

## 4. Stop and risk

- Initial stop = setup low − 1 tick. It is never widened and never moved on the basis of an unfilled order.
- **Risk is computed from the actual fill price** (`entry − stop`). R levels are entry + n × risk.
- For real trades the stop is a **broker-side SL order** placed immediately after the entry fill and verified (see [risk.md](risk.md)).

## 5. Exit modes

| Mode | Behaviour |
|---|---|
| `EXTEND_3R_5R` (baseline) | Keep the original stop until 3R. At 3R check: 2m ADX > 20 and rising, +DI > −DI, +DI rising, −DI falling, SMA20 rising (latest completed 2m candle). Any failure → exit everything (`TARGET_3R`). All pass → extend: at 4R move the stop to +2R (`LOCK_2R`), at 5R exit (`TARGET_5R`). While extended, a completed 2m candle on which any of those conditions fails exits (`MOMENTUM_LOST`). |
| `FIXED_3R` / `FIXED_4R` / `FIXED_5R` | Original stop, exit at the fixed target. |
| `PROGRESSIVE` | 2R → stop to breakeven, 3R → +1R, 4R → +2R, 5R → exit. |
| `EXTEND_PROTECT_1R` | Like the baseline but the stop moves to +1R at the moment the trade extends at 3R. |

**Documented trade-off of the baseline:** between 3R and 4R the stop is still the original stop. An extended trade that reverses there loses −1R (plus costs) even though it touched 3R. The journal flags these with `reached_3r = 1` and exit reason `STOP_LOSS`.

Real trades: the target is executed by the app (modify the resting SL into a marketable limit), the stop by the broker SL. Shadow trades: both are simulated against bid/ask with `virtual_slippage_ticks`.

## 6. Optional filters (all OFF for real trades by default)

Filters are evaluated for every entry attempt and recorded in the journal even when off, so their effect can be measured. A filter that throws fails closed.

| Code | Passes when | Main params |
|---|---|---|
| A | +DI > −DI on the latest completed 2m, 5m and 15m candles | — |
| B | 2m SMA20 rising across 3 consecutive steps (4 completed candles) | — |
| C | Setup range within 0.5–1.5 ATR and stop distance within ATR/tick bounds | `c_*` |
| D | Controlled extension: setup distance ≤ 0.5 ATR, or ≤ 1.0 ATR when 15m ADX > 30 **and rising**; and entry within 1.5 ATR of SMA20. Replaces the baseline strong-trend exception for variants using D. | `d_*` |
| E | Entry above session VWAP and VWAP rising over the last 3 completed 2m candles of today | — |
| F | (SMA20 − SMA200) ≥ 0.5 ATR | `f_min_separation_atr` |
| G | Nearest resistance above entry (confirmed swing highs, previous day high, opening-range high) at least 3R away; passes if there's none | `g_*` |
| H | Setup volume ≤ 1.5 × 20-candle average, and trigger-candle volume, projected to a full candle from elapsed time (min 20 s), ≥ 1.0 × average | `h_*` |
| I | Last two confirmed swing highs and lows both rising | `i_*` |
| J | Spread ≤ 0.05 % and ≤ 3 ticks, best-ask depth ≥ 10 × qty, average 2m volume ≥ 5000, half-spread ≤ 0.1 R, round-trip charges ≤ 0.5 R | `j_*` |

Swing highs/lows need `k` lower highs (higher lows) on **both** sides, so the last `k` candles can never be pivots. No future data is used.

## 7. Shadow variants

All variants see the same market data and have fully independent state (setups, positions, stops, counts). They never place orders. Defaults (`params.DEFAULT_SHADOW_VARIANTS`):

| Id | Variant |
|---|---|
| V0 | Baseline (shadow copy of the real rules, applied to every watchlist stock) |
| V1 | + A |
| V2 | + C |
| V3 | + D |
| V4 | + E |
| V5 | + G |
| V6 | + B |
| V7 | + H |
| V8 | + I |
| V9 | + J |
| V10 | Combined high-priority filters A, C, D, E, G |
| E1 | CLOSE_CONFIRMATION entry |
| E2 | CONFIRM_AND_RETEST entry |
| X1–X5 | FIXED_3R, FIXED_4R, FIXED_5R, PROGRESSIVE, EXTEND_PROTECT_1R exits |

Entry and exit variants change one dimension against the baseline (no Cartesian product). Custom variants can be added in the config.

## 8. Journal

`data/strategy.sqlite` (shared with other strategies; `strategy_id` tells them apart):
- `trades`: one row per completed trade (REAL, SHADOW or REPLAY), with direction, entry/exit, initial and final stop, risk, gross/net P&L and R, charges, MFE/MAE, R milestones and the seconds to reach them, slippage, exit reason, and a `details` JSON with the setup and trigger candles, all indicator snapshots, mandatory and filter results, tick/spread data, stop history and latency.
- `setups`: every setup outcome per variant (`ENTERED`, `EXPIRED`, `INVALIDATED`, `REJECTED`, `NOT_FILLED`) with reason codes. Bearish candles that fail the mandatory conditions are logged once per stock and candle (variant `ALL`), capped at `max_rejection_log_per_day`.
- `stocks`: per-stock lifecycle state.
- `open_trades`: setups and trades of swing and long-term that are still open, so a restart can continue them.

Exit reason codes: `STOP_LOSS`, `BREAKEVEN_STOP`, `PROFIT_LOCK_STOP`, `TARGET_3R`, `TARGET_4R`, `TARGET_5R`, `MOMENTUM_LOST`, `SQUARE_OFF`, `KILL_SWITCH`, `PROTECTIVE_STOP_FAILED`, `INVALID_RISK`, `REMOVED_FROM_WATCHLIST`.

A trade is a **win when net P&L > 0** (after all charges). Gross win rate is reported separately. A net P&L that rounds to ₹0.00 is breakeven.
