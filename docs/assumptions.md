# Assumptions, interpretations and deviations

Decisions made where the spec left room. Each one can be changed. They are listed so you can confirm or overrule them.

## Strategy interpretation

1. **"Rising" and "falling"** compare the latest completed candle with the previous one on the same timeframe, using strict inequalities. "ADX > 20" is strict, so 20.0 fails.
2. **5m and 15m conditions** use the latest *completed* 5m/15m candle at the moment the 2m candle closes. When a 2m, 5m and 15m candle all close together (for example at 09:45), all of them are applied before evaluating.
3. **The trigger candle** is only the single 2m candle immediately after the setup candle. A setup that hasn't triggered by its close expires.
4. **"Bullish trigger candle"** at crossing time means price > the trigger candle's open.
5. **Proximity** is measured from SMA20 to the setup candle's *range*: 0 when SMA20 is inside the candle, otherwise the gap to the nearer end.
6. **Strong-trend exception** waives proximity entirely when 15m ADX > 30. Filter D replaces that with a bounded allowance of 1.0 ATR when 15m ADX > 30 *and rising*.
7. **Entry slippage limit:** min(10 ticks, 0.3 R). Both numbers are my defaults, since the spec only asked for a maximum.
8. **Extension check at 3R** uses the latest completed 2m candle. "Momentum invalid" while extended means any of the six 3R conditions fails on a completed 2m candle.
9. **Filter B** "rising over 3 candles" means three consecutive increases (4 completed values).
10. **Filter E** means price above VWAP *and* VWAP rising over the last 3 completed candles of today.
11. **Filter H** projects the trigger candle's volume to a full candle from the elapsed time, and needs at least 20 s before projecting, so the first seconds of a candle don't inflate the projection.
12. **Filter G** treats "no resistance found above entry" as a pass.
13. **V10** combines the filters I judged high-priority: A, C, D, E and G. H, I and J were left out because they need tick-level data that replay can't validate.
14. **Win** means net P&L > 0. A trade whose net P&L rounds to ₹0.00 is breakeven, not a win.

## Engineering decisions

15. **Broker-side SL** is a stop-limit (SL) order with its limit 20 ticks beyond the trigger, not SL-M. SEBI's 2026 rules require market protection on SL-M, and a limit keeps fills bounded. In a gap through the trigger and the limit, the app converts the order to a marketable limit after 3 s.
16. **Exits modify the resting SL** into a limit order instead of placing a separate sell. This means there is never a moment with two sell orders that could both fill and leave a short position.
17. **Restart policy:** swing and long-term positions are resumed. An intraday position found open at the broker on startup is adopted and **exited**. It is not resumed, because the setup, R levels and extension state aren't restored. Its existing SL is reused as the exit order. A trade closed this way does **not** count toward the stock's 10-trade quota, because the strategy can't tie it to a setup. You may want to count it by hand.
18. **Paper and live progress are kept separately**, so paper trades don't use up live quota.
19. **In live mode every stock starts disabled**, regardless of `enabled = true` in the config.
20. **Shadow V0** runs on every watchlist stock. The real V0 runs only on enabled ones.
21. **Global cooldown** (`cooldown_seconds`) applies across all stocks. The example config sets 60 s.
22. **Indicators carry across days** (only VWAP resets), like Kite charts.
23. **Replay:** filter J can't be evaluated because there's no bid/ask, so V9 has no replay trades. Ambiguous bars are resolved against the trade.

23a. **Overnight holding** is limited to paper mode and replay. A live position would have no protective stop at the broker overnight (see [timeframes.md](timeframes.md)).
23b. **Long-term entries:** "the candle immediately after the setup" is the next trading day, inside its entry window. The spec was written for 2m candles, so this is configurable (`setup_valid_candles`, `setup_low_invalidates` and the entry window, per profile).
23d. **Replay of other strategies** applies no account-level limits and gives tick strategies two prices per bar, plus the breakout levels they name (see [adding-a-strategy.md](adding-a-strategy.md)).
23e. **Traffic Light** has its own list of assumptions and open questions in [traffic-light.md](traffic-light.md). Its rules come from the owner's specification; none could be checked against the original video.
23f. **Market sessions** restrict entries only, and only for strategies that ask for it. An entry belongs to the session in which the order is sent. A plain list never applies to swing or long-term (see [market-sessions.md](market-sessions.md)).
23g. **Trend Pullback** lists its interpretations in [trend-pullback.md](trend-pullback.md#where-the-specification-left-room).
23c. **Exits decided at 15:30** for swing and long-term are filled at the next open, not at the closing price.

## Things I could not verify

24. **MIS eligibility** per stock isn't in the Kite instrument master. All 20 watchlist stocks are large F&O names that Zerodha normally allows for MIS. An order for a stock that isn't allowed would be rejected by the broker and alerted.
25. **NSE holidays for 2027** weren't final when this was written, so `session.holidays` is empty. Fill it from NSE's circular.
26. **Charges** are from zerodha.com/charges as of December 2026.
27. **Real-data performance:** unknown. See [testing.md](testing.md).

## Deviations from the spec

- **The 60–65% win rate and 1:3 average R:R targets are not met by any evidence yet.** Nothing was tuned to hit them. The synthetic replay is negative after costs, and a random walk can't show an edge anyway.
- **SELL is not implemented.** The design allows it (`BuyRules` with sign = +1; a `SellRules` with sign = −1 would mirror it), as the spec asked.
