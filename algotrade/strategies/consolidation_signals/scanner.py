"""The Consolidation Opportunity Scanner, asked about one stock at one moment from candles a strategy
has. Nothing of the scanner is copied: its own detection (``consolidation.scan``) and description
(``consolidation._describe``) run on its own candle history (``bars.history``), given the candles as if
fetched for a scanner run. So a replay judges signals exactly as the scanner does.

What differs from a scanner run, and is said in docs/cbc.md and docs/clsr.md: the calendar is the stock's own candles
(no NIFTY candles are at hand), so a candle missing from the data is no gap here; and the price is the
close of the last completed execution candle, not a live quote.
"""

from __future__ import annotations

from datetime import datetime

from ...clock import IST
from ...marketdata.candles import candle_end
from ...models import Candle
from ...scanners.bars import History, history
from ...scanners.consolidation import Event, _describe, scan
from ...scanners.kinds import Market, Stock

def iso(t: datetime) -> str:
    return f"{t.astimezone(IST):%Y-%m-%dT%H:%M:%S}+05:30"


def rows(candles: list[Candle]) -> list[tuple]:
    """Completed candles as ``Stock.native`` rows."""
    return [(iso(c.start), iso(candle_end(c)), c.open, c.high, c.low, c.close, c.volume, True) for c in candles]


def evaluate(symbol: str, timeframe: str, candles: list[Candle], params: dict, price: float, moment: datetime,
             traded: tuple[str, ...], volume: tuple[str, list[Candle]] | None = None
             ) -> tuple[History, list[tuple[dict, Event]]]:
    """The scanner's signals of the types ``traded`` of ``symbol`` at ``moment``: (record, event), oldest first.
    ``candles``: completed candles of ``timeframe``; ``volume``: the shorter ones it estimates volume from."""
    own = rows(candles)
    native = {timeframe: (own, own)}
    if volume is not None:
        shorter = rows(volume[1])
        native[volume[0]] = (shorter, shorter)
    stock = Stock(symbol, {}, {}, moment.astimezone(IST).date().isoformat(), 0,
                  market=Market(as_of=moment, historical=True), native=native)
    h = history(stock, False, timeframe)
    if len(h.days) <= params["min_sessions"]:
        return h, []
    events, _ = scan(h, params)
    return h, [(_describe(stock, h, ev, price, params), ev) for ev in events if ev.signal in traded]


def signal_id(symbol: str, timeframe: str, h: History, ev: Event) -> str:
    return f"{symbol}:{timeframe}:{h.days[ev.e].key}:{h.days[ev.confirmed].key}:{ev.signal}"
