"""Template for a strategy. It contains no trading rules; copy it and fill in
``on_candle`` / ``on_tick`` when the rules are ready.

A strategy only reads market data and returns Signals. It never places orders:
the execution engine applies risk checks, sizing, order handling and exits.

It never names a candle length either. It names the roles it needs, and the
trading profile in config.toml (scalping, intraday, swing, long-term) says which
candles those are and whether positions may be held overnight:

    [[strategies]]
    name = "my_strategy"
    class = "strategies.my_strategy:MyStrategy"
    symbols = ["NSE:RELIANCE"]
    [strategies.params]
    profiles = ["intraday", "swing"]     # one independent instance each

Replay it with ``python -m algotrade replay --strategy my_strategy --from ... --to ...``.
Its trades are journalled and reported without extra code: docs/adding-a-strategy.md.
"""

from algotrade.models import Direction  # noqa: F401  (used when rules are added)
from algotrade.strategy.base import Strategy
from algotrade.strategy.options import OptionExecution  # noqa: F401
from algotrade.strategy.stops import FixedStop, StructureStop, Target, TrailingStop  # noqa: F401


class TemplateStrategy(Strategy):
    version = "1"                   # change it when the rules change; stored with every trade
    roles = ("TREND", "EXECUTION")  # any of TREND, PULLBACK, EXECUTION
    tick_based = False              # True to receive every tick in on_tick

    @classmethod
    def history_candles(cls, params):
        # Completed candles to load per role before trading, e.g. for a 200-period average.
        return {"TREND": 100, "EXECUTION": 250}

    def on_start(self, ctx):
        # History is preloaded here: ctx.candles(token, "TREND") has completed warm-up candles.
        pass

    def on_candle(self, ctx, candle):
        if candle.timeframe != self.minutes("EXECUTION"):
            return None
        # candle.complete is always True here. Peek at the live bar with
        # ctx.forming(candle.token, "EXECUTION"). Trend: ctx.candles(token, "TREND", n=20).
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
        # With daily candles, act here: on_candle runs at 15:30, when no entry is allowed.
        # ctx.candles(tick.token, "EXECUTION")[-1] is then yesterday's candle.
        return None


class SingleTimeframeTemplate(Strategy):
    """One role: the candle can be chosen in the config without touching the code.

        [strategies.params]
        profile = "intraday"
        timeframe = "10m"                 # optional; default is the profile's EXECUTION candle
        # timeframes = ["5m", "15m"]      # or several, one independent instance each
    """

    roles = ("EXECUTION",)

    def on_candle(self, ctx, candle):
        return None
