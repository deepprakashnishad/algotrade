"""Template for a strategy. It contains no trading rules; copy it and fill in
``on_candle`` / ``on_tick`` when the rules are ready.

A strategy only reads market data and returns Signals. It never places orders:
the execution engine applies risk checks, sizing, order handling and exits.
"""

from algotrade.models import Direction  # noqa: F401  (used when rules are added)
from algotrade.strategy.base import Strategy
from algotrade.strategy.options import OptionExecution  # noqa: F401
from algotrade.strategy.stops import FixedStop, StructureStop, Target, TrailingStop  # noqa: F401


class TemplateStrategy(Strategy):
    timeframes = (1, 5)      # completed candles delivered to on_candle
    tick_based = False       # True to receive every tick in on_tick

    def on_start(self, ctx):
        # History is preloaded here: ctx.candles(token, 5) has completed warm-up candles.
        pass

    def on_candle(self, ctx, candle):
        # candle.complete is always True here. Peek at the live bar with
        # ctx.forming(candle.token, 5). Multi-timeframe: ctx.candles(token, 15, n=20).
        #
        # Example shape of a signal (NOT a rule):
        # return ctx.signal(
        #     candle.token, Direction.BULLISH,
        #     stop=StructureStop(level=swing_low, buffer=2),
        #     target=Target(rr=2),
        #     execution=OptionExecution(moneyness=0),   # or omit to trade the equity itself
        #     candle=candle, reason="describe why",
        # )
        return None

    def on_tick(self, ctx, tick):
        return None
