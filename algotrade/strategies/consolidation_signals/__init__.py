"""What the strategies trading signals of the Consolidation Opportunity Scanner share: CBC V1
(breakouts and breakdowns) and CLSR V1 (liquidity sweeps).

- ``config``: the scanner, execution and pullback settings, the one effective scanner configuration,
  supported timeframe pairs.
- ``scanner``: the scanner asked about one stock at one moment from the strategy's own candles.
- ``setup``: one opportunity's candles, bookkeeping, impulse and pullback measurements, the candle that
  confirms an entry, stop-distance and proximity limits.
- ``structure``: confirmed swing pivots, known only once their right-hand candles have completed.
- ``strategy``: the lifecycle (timeframes, activation, execution ATR, orders, journal).
- ``research``: the variant comparison.

The rules of each strategy stay its own: docs/cbc.md, docs/clsr.md.
"""
