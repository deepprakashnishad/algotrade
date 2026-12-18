"""The kinds of scanner. Each measures one number per stock and says whether it passes.

Candles are 15-minute ones that have ended. Kinds with a timeframe read candles of it fetched from
Kite at that interval (``Stock.native``, ``bars.history``); built from the 15-minute ones only for a
stock made by hand, as in tests. "Daily" values of the other kinds are built from 15-minute candles
and use whole days only, so today joins them once it is over. A stock whose value can't be measured
doesn't pass.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..clock import IST
from ..indicators import RSI, WilderDMI
from ..marketdata.candles import SESSION_CLOSE, SESSION_OPEN, resample
from ..models import Candle
from ..opportunity import WHOLE_DAY
from ..strategies.trend_pullback.structure import HIGH, LOW, Pivot, Swings, last_impulse
from ..timeframes import DAY_MIN

WHOLE = 20  # candles that make a whole day: above special sessions, with room for a quiet stock's gaps
CRORE = 1e7
CANDLE = 15  # minutes; candles are numbered from the start of the session, see ``opportunity.by_day``


# ------------------------------------------------------------------ settings
@dataclass(frozen=True)
class Param:
    name: str
    label: str
    default: float | str | None
    low: float | None = None
    high: float | None = None
    whole: bool = False
    optional: bool = False  # empty: no limit
    choices: tuple[tuple[str, str], ...] = ()
    flag: bool = False  # yes or no

    def clean(self, value):
        if self.flag:
            if not isinstance(value, bool):
                raise ValueError(f"{self.label} must be true or false")
            return value
        if value is None or value == "":
            if self.optional:
                return None
            raise ValueError(f"{self.label} is required")
        if self.choices:
            if value not in [c for c, _ in self.choices]:
                raise ValueError(f"{self.label} must be one of {', '.join(c for c, _ in self.choices)}")
            return value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{self.label} must be a number")
        if self.whole and value != int(value):
            raise ValueError(f"{self.label} must be a whole number")
        if (self.low is not None and value < self.low) or (self.high is not None and value > self.high):
            limits = f"at least {self.low:g}" if self.high is None else f"between {self.low:g} and {self.high:g}"
            raise ValueError(f"{self.label} must be {limits}")
        return int(value) if self.whole else float(value)


@dataclass(frozen=True)
class Kind:
    id: str
    title: str
    about: str
    unit: str  # "₹", "₹ cr", "%", "x" or ""
    params: tuple[Param, ...]
    measure: Callable[[Stock, dict], float | None]
    rule: Callable[[dict], str]
    passes: Callable[[float, dict], bool] | None = None  # None: it ranks instead of filtering, see ``top``
    check: Callable[[dict], None] | None = None
    # A kind may return a record instead of a number: a dict with at least "passed", "value" (the number
    # it ranks by, or None), "text" and "reasons". With ``records`` it is asked about every stock, also one
    # without prices, and the result lists all its records.
    records: bool = False
    order: Callable[[dict[str, dict], dict], list[str]] | None = None  # puts the stocks that passed in order
    quotes: Callable[[dict], bool] = lambda p: False                   # needs live bid and ask
    warnings: Callable[[dict[str, dict], dict, Market], list[str]] | None = None
    # the candle timeframes (``CANDLE_TIMEFRAMES`` ids) it reads; a run fetches each from Kite at its own interval
    timeframes: Callable[[dict], tuple[str, ...]] = lambda p: _own_timeframe(p)

    def clean(self, params: dict) -> dict:
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        if unknown := set(params) - {p.name for p in self.params}:
            raise ValueError(f"{self.title} has no setting {', '.join(sorted(unknown))}")
        out = {p.name: p.clean(params.get(p.name, p.default)) for p in self.params}
        if self.check:
            self.check(out)
        return out


KINDS: dict[str, Kind] = {}


def kind(id: str, title: str, about: str, unit: str, params: tuple[Param, ...], rule, passes=None, check=None, **more):
    """Registers a function ``(stock, params) -> number or None`` as a kind of scanner."""
    def add(measure):
        KINDS[id] = Kind(id, title, about, unit, params, measure, rule, passes, check, **more)
        return measure
    return add


# -------------------------------------------------------------------- prices
@dataclass(frozen=True)
class Market:
    """What is the same for every stock of a run. Names are without ``NSE:``."""
    as_of: datetime                    # the moment the run looks at
    historical: bool = False           # a past day or time was asked for: what is only known live doesn't count
    fno: frozenset[str] | None = None  # stocks that have futures and options now
    todays_list: bool = False          # the stocks to start with came from ``fno``
    tokens: dict[str, int] = field(default_factory=dict)
    quotes: dict[str, dict] | None = None  # None: nobody asked for them
    quoted_at: datetime | None = None


@dataclass
class Stock:
    """What is known of one stock at the moment of the run: earlier days, and the candles of
    ``date`` that had ended. ``upto``: how many of them the index has, the same for every stock."""
    symbol: str
    days: dict[str, dict[int, tuple]]
    index: dict[str, dict[int, tuple]]
    date: str
    upto: int
    memo: dict = field(default_factory=dict)
    market: Market | None = None
    # Candles fetched from Kite at their own interval, by timeframe id: (the stock's, NIFTY's), each a list
    # of (start, end, open, high, low, close, volume, done) with ISO times, oldest first. Cut here to what
    # was known at ``moment``: ``done`` if it had ended by then, and a candle still forming only on a live run.
    native: dict[str, tuple[list, list]] = field(default_factory=dict)

    def __post_init__(self):
        today = {q: c for q, c in self.days.get(self.date, {}).items() if q < self.upto}
        self.days = {d: c for d, c in self.days.items() if d < self.date} | {self.date: today}
        live = self.market is not None and not self.market.historical
        self.native = {tf: (_known(rows, self.date, self.moment, live), _known(index, self.date, self.moment, live))
                       for tf, (rows, index) in self.native.items()}

    @property
    def moment(self) -> str:
        """ISO time the run looks at: the end of a past day, the time asked for, or the moment of a live run."""
        if self.market is None:
            return f"{self.date}T{SESSION_CLOSE:%H:%M}:00+05:30"
        return f"{self.market.as_of.astimezone(IST):%Y-%m-%dT%H:%M:%S}+05:30"

    @property
    def today(self) -> dict[int, tuple]:
        return self.days[self.date]

    @property
    def price(self) -> float:
        return self.last[1]

    @property
    def last(self) -> tuple[str, float, str]:
        """(ISO end, close, timeframe id) of the latest candle of ``date`` that had ended: a 15-minute one,
        or a shorter one fetched for the run, so that every scanner compares the same, freshest price."""
        if "last" not in self.memo:
            q = max(self.today)
            minutes = 9 * 60 + 15 + CANDLE * (q + 1)
            best = (f"{self.date}T{min(minutes, 930) // 60:02d}:{min(minutes, 930) % 60:02d}:00+05:30", self.today[q][3], "15m")
            for tf, (rows, _) in self.native.items():
                done = [r for r in rows if r[7] and r[0].startswith(self.date) and r[0][10:11] == "T" and r[0][11:16] != "00:00"]
                if done and done[-1][1] > best[0]:
                    best = (done[-1][1], done[-1][5], tf)
            self.memo["last"] = best
        return self.memo["last"]

    @property
    def over(self) -> bool:
        return self.upto >= WHOLE_DAY

    def daily(self, with_today: bool = True) -> list[tuple]:
        """(open, high, low, close, volume, turnover) of whole days; ``date`` only once it is over."""
        if "daily" not in self.memo:
            self.memo["daily"] = [(d, _bar(list(c.values()))) for d, c in self.days.items()
                                  if len(c) >= WHOLE and (d < self.date or self.over)]
        return [bar for d, bar in self.memo["daily"] if with_today or d < self.date]


def _known(rows: list, day: str, moment: str, live: bool) -> list:
    """``rows`` as known at ``moment``: those that had ended, and on a live run the one still forming."""
    out = []
    for r in rows:
        if r[0][:10] > day:
            break
        done = r[1] <= moment
        if done or (live and r[0] <= moment):
            out.append((*r[:7], done))
    return out


def _bar(candles: list[tuple]) -> tuple:
    return (candles[0][0], max(c[1] for c in candles), min(c[2] for c in candles), candles[-1][3],
            sum(c[4] for c in candles), sum(c[3] * c[4] for c in candles))


# ----------------------------------------------------------------- the kinds
def _limits(low_label: str, high_label: str, low=None, high=None, least=None) -> tuple[Param, Param]:
    return (Param("min", low_label, low, least, optional=True), Param("max", high_label, high, least, optional=True))


def _some_limit(p: dict) -> None:
    if p["min"] is None and p["max"] is None:
        raise ValueError("set a lowest or a highest value")
    _in_order(p)


def _in_order(p: dict) -> None:
    if None not in (p["min"], p["max"]) and p["min"] > p["max"]:
        raise ValueError("the lowest value is above the highest")


def _inside(x: float, p: dict) -> bool:
    return (p["min"] is None or x >= p["min"]) and (p["max"] is None or x <= p["max"])


def _at_least(x: float, p: dict) -> bool:
    return x >= p["min"]


def _span(p: dict, before: str = "", after: str = "") -> str:
    def show(x):
        number = f"{x:,.2f}".rstrip("0").rstrip(".")
        return f"{before}{number}{after}"
    if p["min"] is None and p["max"] is None:
        return "of any size"
    if p["min"] is None:
        return f"at most {show(p['max'])}"
    return f"at least {show(p['min'])}" if p["max"] is None else f"{show(p['min'])} to {show(p['max'])}"


def _days(default: int, high: int = 250, label: str = "Days") -> Param:
    return Param("days", label, default, 2, high, whole=True)


# ------------------------------------------------------------ timeframes
# Candles every scanner run can build from its 15-minute history; see bars.py. Daily is the default,
# so a scanner saved before it had a timeframe stays daily.
CANDLE_TIMEFRAMES = (("2m", "2 minutes"), ("5m", "5 minutes"), ("15m", "15 minutes"), ("30m", "30 minutes"), ("1h", "1 hour"),
                     ("4h", "4 hours"), ("1d", "Daily"), ("1w", "Weekly"))


# The older kinds name timeframes by minutes; the timeframe id each stands for.
MINUTES = {"2": "2m", "5": "5m", "15": "15m", "30": "30m", "60": "1h", "240": "4h", "day": "1d", "week": "1w"}
REACTIONS = (("2", "2 minutes"), ("5", "5 minutes"), ("15", "15 minutes"), ("30", "30 minutes"), ("60", "1 hour"))


def _own_timeframe(p: dict) -> tuple[str, ...]:
    return (p["timeframe"],) if p.get("timeframe") in dict(CANDLE_TIMEFRAMES) else ()


def _timeframe() -> Param:
    return Param("timeframe", "Timeframe", "1d", choices=CANDLE_TIMEFRAMES)


def _count(default: int, high: int = 250, label: str = "Candles") -> Param:
    """How many candles; still named ``days`` so that saved scanners keep working."""
    return Param("days", f"{label} (days on Daily)", default, 2, high, whole=True)


def _unit(p: dict, n: int = 2) -> str:
    one, many = {"1d": ("day", "days"), "1w": ("week", "weeks")}.get(p["timeframe"], ("candle", "candles"))
    return one if n == 1 else many


def _on(p: dict) -> str:
    """What the rule adds for candles that aren't daily."""
    return "" if p["timeframe"] == "1d" else f" ({dict(CANDLE_TIMEFRAMES)[p['timeframe']].lower()} candles)"


def _candles(s: "Stock", p: dict, ended: bool = False, before_price: bool = False) -> list[tuple]:
    """Completed candles of the scanner's timeframe, oldest first: (open, high, low, close, volume, turnover).

    Daily candles are exactly what the daily kinds always used: ``daily`` (today from 15:15 on),
    ``_ended`` (today from 15:30 on) or, ``before_price``, the days before today. Other timeframes come
    from ``bars.history``: completed candles only, and with ``before_price`` without the one the last
    price belongs to, so that a price is compared with the candles before it, as with days."""
    tf = p.get("timeframe", "1d")
    if tf == "1d" and tf not in s.native:
        return s.daily(with_today=False) if before_price else _ended(s) if ended else s.daily()
    from .bars import history  # bars builds on this module
    rows = history(s, False, tf).days
    if before_price and rows and s.today and rows[-1].end >= s.last[0]:
        rows = rows[:-1]
    return [(b.open, b.high, b.low, b.close, b.volume, b.close * b.volume) for b in rows]


@kind("price", "Price", "The last price.", "₹", _limits("Lowest price", "Highest price", 100, None, 0),
      lambda p: f"Price {_span(p, '₹')}", _inside, _some_limit)
def price(s: Stock, p: dict):
    return s.price


@kind("turnover", "Turnover", "Average value traded per day. Low turnover means wide spreads.", "₹ cr",
      (Param("min", "At least (₹ crore a day)", 100, 0), _days(20)),
      lambda p: f"Turnover at least ₹{p['min']:,g} crore a day over {p['days']} days", _at_least)
def turnover(s: Stock, p: dict):
    bars = s.daily()[-p["days"]:]
    return sum(b[5] for b in bars) / len(bars) / CRORE if len(bars) == p["days"] else None


@kind("change", "Change today", "The last price against the last close. Use negative numbers for falls.", "%",
      _limits("Lowest change (%)", "Highest change (%)", 1, None),
      lambda p: f"Change today {_span(p, after='%')}", _inside, _some_limit)
def change(s: Stock, p: dict):
    bars = s.daily(with_today=False)
    return (s.price / bars[-1][3] - 1) * 100 if bars else None


@kind("gap", "Gap at the open", "The first price of the day against the last close. Use negative numbers for a gap down.", "%",
      _limits("Lowest gap (%)", "Highest gap (%)", 0.5, None),
      lambda p: f"Gap {_span(p, after='%')}", _inside, _some_limit)
def gap(s: Stock, p: dict):
    bars = s.daily(with_today=False)
    return (s.today[0][0] / bars[-1][3] - 1) * 100 if bars and 0 in s.today else None


@kind("relative_volume", "Relative volume", "Volume since the open against the average until the same time of day.", "x",
      (Param("min", "At least (times the usual)", 1.5, 0), _days(20, 100)),
      lambda p: f"Volume at least {p['min']:g}x the usual of {p['days']} days", _at_least)
def relative_volume(s: Stock, p: dict):
    def until(candles):
        return sum(c[4] for q, c in candles.items() if q < s.upto)
    past = [until(c) for d, c in s.days.items() if d < s.date and len(c) >= WHOLE][-p["days"]:]
    return until(s.today) / (sum(past) / len(past)) if len(past) == p["days"] and sum(past) else None


@kind("sma", "Moving average", "The last price against the average close of the last completed candles, daily by default.", "%",
      (_timeframe(), Param("side", "The price is", "above", choices=(("above", "Above"), ("below", "Below"))), _count(50)),
      lambda p: f"Price {p['side']} its {p['days']}-{_unit(p, 1)} average{_on(p)}", lambda x, p: x > 0 if p["side"] == "above" else x < 0)
def sma(s: Stock, p: dict):
    closes = [b[3] for b in _candles(s, p)[-p["days"]:]]
    return (s.price / (sum(closes) / len(closes)) - 1) * 100 if len(closes) == p["days"] else None


def _last(update, rows: list[tuple], n: int) -> float | None:
    """Wilder's smoothing remembers its start, so it gets at least five lengths of history."""
    value = None
    for row in rows:
        value = update(*row)
    return value if len(rows) >= 5 * n else None


@kind("rsi", "RSI", "Relative Strength Index of the closes of completed candles, daily by default.", "",
      (_timeframe(), *_limits("Lowest RSI", "Highest RSI", 50, 70, 0), _count(14, 50, "Length in candles")),
      lambda p: f"{_tf_name(p)} RSI({p['days']}) {_span(p)}", _inside, _some_limit)
def rsi(s: Stock, p: dict):
    return _last(RSI(p["days"]).update, [(b[3],) for b in _candles(s, p)], p["days"])


def _tf_name(p: dict) -> str:
    return "Daily" if p["timeframe"] == "1d" else dict(CANDLE_TIMEFRAMES)[p["timeframe"]].capitalize()


@kind("adx", "Trend strength (ADX)", "ADX of completed candles, daily by default. High means a strong trend, up or down.", "",
      (_timeframe(), Param("min", "At least", 20, 0, 100), _count(14, 50, "Length in candles")),
      lambda p: f"{_tf_name(p)} ADX({p['days']}) at least {p['min']:g}", _at_least)
def adx(s: Stock, p: dict):
    return _adx(_candles(s, p), p["days"])


def _adx(bars: list[tuple], n: int) -> float | None:
    dmi = WilderDMI(n)
    return _last(lambda *bar: dmi.update(*bar)[0], [b[1:4] for b in bars], n)


@kind("atr", "Average range (ATR)", "The average true range of a candle as a share of the price, daily by default.", "%",
      (_timeframe(), *_limits("Lowest range (%)", "Highest range (%)", 1.5, None, 0), _count(14, 100)),
      lambda p: f"{_tf_name(p)} range over {p['days']} {_unit(p)} {_span(p, after='%')}", _inside, _some_limit)
def atr(s: Stock, p: dict):
    bars = _candles(s, p)[-p["days"] - 1:]
    ranges = [max(b[1], a[3]) - min(b[2], a[3]) for a, b in zip(bars, bars[1:])]
    return sum(ranges) / len(ranges) / s.price * 100 if len(ranges) == p["days"] else None


@kind("extreme", "Near a high or low", "How far the last price is from the highest or lowest price of the earlier candles, daily by default. "
      "A price beyond it, a breakout, counts as near.", "%",
      (_timeframe(), Param("which", "Compare with the", "high", choices=(("high", "Highest price"), ("low", "Lowest price"))), _count(20),
       Param("within", "Within (%)", 1, 0)),
      lambda p: f"Within {p['within']:g}% of the {p['days']}-{_unit(p, 1)} {p['which']}{_on(p)}, or beyond it",
      lambda x, p: x >= -p["within"] if p["which"] == "high" else x <= p["within"])
def extreme(s: Stock, p: dict):
    level = _level(s, p["which"], p["days"], p.get("timeframe", "1d"))
    return None if level is None else (s.price / level - 1) * 100


def _level(s: Stock, which: str, days: int, timeframe: str = "1d") -> float | None:
    """Highest high or lowest low of the completed candles before the one of the last price: the
    whole days before ``date`` on daily candles."""
    bars = _candles(s, {"timeframe": timeframe}, before_price=True)[-days:]
    if len(bars) < days:
        return None
    return max(b[1] for b in bars) if which == "high" else min(b[2] for b in bars)


# ----------------------------------------------------- patterns and breakouts
def _ended(s: Stock) -> list[tuple]:
    """Daily candles that are final. ``daily`` counts today from 15:15 on, here it has to be over."""
    final = s.market is None or f"{s.market.as_of:%Y-%m-%dT%H:%M}" >= f"{s.date}T{SESSION_CLOSE:%H:%M}"
    return s.daily(with_today=final)


def _height(high: float, low: float) -> float:
    return round(high - low, 6)  # equal ranges stay equal, whatever the price


def _ratio(x: float, usual: list[float], n: int) -> float | None:
    """``x`` against the mean of ``n`` values."""
    return x / (sum(usual) / n) if len(usual) == n and sum(usual) > 0 else None


@kind("narrow_range", "Narrow range (NR4, NR7)", "The range of the last completed candle against the narrowest of the candles before it, "
      "daily by default. Below 100% it is the narrowest of all. 4 candles is NR4, 7 is NR7.", "%",
      (_timeframe(), _count(7, label="Candles, with the last one")),
      lambda p: f"Narrowest range of {p['days']} {_unit(p)} (NR{p['days']}){_on(p)}", lambda x, p: x < 100)
def narrow_range(s: Stock, p: dict):
    ranges = [_height(b[1], b[2]) for b in _candles(s, p, ended=True)[-p["days"]:]]
    return ranges[-1] / min(ranges[:-1]) * 100 if len(ranges) == p["days"] and min(ranges[:-1]) > 0 else None


@kind("inside_day", "Inside day or candle", "The last completed candle stayed within the high and low of the one before, "
      "daily by default. The same high and low don't count.",
      "yes", (_timeframe(),), lambda p: f"Inside the range of the {_unit(p, 1)} before{_on(p)}", lambda x, p: x == 1)
def inside_day(s: Stock, p: dict):
    bars = _candles(s, p, ended=True)[-2:]
    if len(bars) < 2:
        return None
    (_, high, low, *_), (_, h, l, *_) = bars
    return int(h <= high and l >= low and (h < high or l > low))


@kind("wide_range", "Wide range day or candle", "The range of the last completed candle against the average of the candles before it, "
      "daily by default.", "x",
      (_timeframe(), Param("min", "At least (times the average)", 1.5, 0), _count(20)),
      lambda p: f"Range at least {p['min']:g}x the average of the {p['days']} {_unit(p)} before{_on(p)}", _at_least)
def wide_range(s: Stock, p: dict):
    ranges = [_height(b[1], b[2]) for b in _candles(s, p, ended=True)[-p["days"] - 1:]]
    return _ratio(ranges[-1], ranges[:-1], p["days"]) if ranges else None


def _back() -> Param:
    return Param("back", "Compared with candles earlier (days on Daily)", 3, 1, 50, whole=True)


@kind("sma_slope", "Moving average slope", "How much the average close has changed. Negative numbers mean it is falling.", "%",
      (_timeframe(), *_limits("Lowest slope (%)", "Highest slope (%)"), _count(20), _back()),
      lambda p: f"{p['days']}-{_unit(p, 1)} average: change over {p['back']} {_unit(p, p['back'])} {_span(p, after='%')}{_on(p)}", _inside, _in_order)
def sma_slope(s: Stock, p: dict):
    n, back = p["days"], p["back"]
    closes = [b[3] for b in _candles(s, p, ended=True)[-n - back:]]
    return (sum(closes[-n:]) / sum(closes[:n]) - 1) * 100 if len(closes) == n + back else None


@kind("adx_slope", "ADX slope", "How many points the ADX has changed, daily by default. Rising means a strengthening trend, up or down.", "",
      (_timeframe(), *_limits("Lowest change (points)", "Highest change (points)"), _count(14, 50, "Length in candles"), _back()),
      lambda p: f"{_tf_name(p)} ADX({p['days']}): change over {p['back']} {_unit(p, p['back'])} {_span(p)}", _inside, _in_order)
def adx_slope(s: Stock, p: dict):
    bars = _candles(s, p, ended=True)
    now, before = _adx(bars, p["days"]), _adx(bars[:-p["back"]], p["days"])
    return None if now is None or before is None else now - before


@kind("gap_retention", "Gap kept", "How much of the opening gap is left now. 100%: at the open. 0%: back at the last close. Below 0%: beyond it. "
      "Stocks without such a gap are not judged.", "%",
      (Param("side", "Gap", "any", choices=(("any", "Up or down"), ("up", "Up"), ("down", "Down"))), Param("min_gap", "Smallest gap (%)", 0.5, 0),
       *_limits("Lowest share kept (%)", "Highest share kept (%)")),
      lambda p: f"Gap {'' if p['side'] == 'any' else p['side'] + ' '}of at least {p['min_gap']:g}%, share kept {_span(p, after='%')}", _inside, _in_order)
def gap_retention(s: Stock, p: dict):
    size = gap(s, {})
    if not size or round(abs(size), 6) < p["min_gap"] or p["side"] == ("down" if size > 0 else "up"):
        return None
    last = s.daily(with_today=False)[-1][3]
    return (s.price - last) / (s.today[0][0] - last) * 100


@kind("volatility_expansion", "Volatility expansion", "Today's range so far against the average range until the same time of day.", "x",
      (Param("min", "At least (times the usual)", 1.5, 0), _days(20, 100)),
      lambda p: f"Range so far at least {p['min']:g}x the usual of {p['days']} days", _at_least)
def volatility_expansion(s: Stock, p: dict):
    def until(candles):
        known = [c for q, c in candles.items() if q < s.upto]
        return _height(max(c[1] for c in known), min(c[2] for c in known)) if known else 0
    past = [until(c) for d, c in s.days.items() if d < s.date and len(c) >= WHOLE][-p["days"]:]
    return _ratio(until(s.today), past, p["days"])


_SIDE = Param("side", "Direction", "bullish", choices=(("bullish", "Bullish, above the high"), ("bearish", "Bearish, below the low")))
_BEYOND = Param("min", "Beyond it by at least (%)", 0, 0)


def _broken(x: float, p: dict) -> bool:
    x = round(x if p["side"] == "bullish" else -x, 9)
    return x > 0 and x >= p["min"]


def _breakout(p: dict, of: str) -> str:
    by = f" by at least {p['min']:g}%" if p["min"] else ""
    return f"{'Above the high' if p['side'] == 'bullish' else 'Below the low'} of {of}{by}"


@kind("level_breakout", "Breakout of earlier candles", "The last price against the highest high or lowest low of the completed candles "
      "before the current one, daily by default: the days before today. It says that the price is beyond it now, not when it got there.", "%",
      (_timeframe(), _SIDE, Param("days", "Candles (days on Daily)", 1, 1, 250, whole=True), _BEYOND),
      lambda p: _breakout(p, f"the last {p['days']} {_unit(p)}" if p["days"] > 1 else f"the last {_unit(p, 1)}") + _on(p), _broken)
def level_breakout(s: Stock, p: dict):
    return extreme(s, {"which": "high" if p["side"] == "bullish" else "low", "days": p["days"], "timeframe": p["timeframe"]})


def _whole_candles(p: dict) -> None:
    if p["minutes"] % CANDLE:
        raise ValueError(f"the opening range must be a multiple of {CANDLE} minutes")


@kind("opening_range_breakout", "Opening range breakout", "The last price against the high or low of the first minutes of the day. "
      f"Not judged before these are over. Multiples of {CANDLE} minutes.", "%",
      (_SIDE, Param("minutes", "Opening range (minutes)", CANDLE, CANDLE, 300, whole=True), _BEYOND),
      lambda p: _breakout(p, f"the first {p['minutes']} minutes"), _broken, _whole_candles)
def opening_range_breakout(s: Stock, p: dict):
    first = range(p["minutes"] // CANDLE)
    if any(q not in s.today for q in first):  # not over yet, or a candle is missing
        return None
    level = max(s.today[q][1] for q in first) if p["side"] == "bullish" else min(s.today[q][2] for q in first)
    return (s.price / level - 1) * 100


@kind("failed_breakout", "Failed breakout", "The price went beyond the high or low of the days before today, and a candle soon closed back inside. "
      "+1: back above the low. -1: back below the high. 0: neither, or both at once. A description of the price, not an entry signal.", "rejection",
      (Param("side", "Failed breakout", "either", choices=(("either", "Either"), ("bullish", "Bullish, above the high"), ("bearish", "Bearish, below the low"))),
       Param("days", "Days", 1, 1, 250, whole=True),
       Param("timeframe", "Candles", str(CANDLE), choices=REACTIONS),
       Param("min", "Beyond it by at least (%)", 0.05, 0), Param("within", "Back inside within (candles)", 3, 0, 25, whole=True),
       Param("age", "At most this long ago (candles)", 3, 0, 25, whole=True)),
      lambda p: f"Failed {'' if p['side'] == 'either' else p['side'] + ' '}breakout of {p['days']} {'day' if p['days'] == 1 else 'days'} by at least {p['min']:g}%, "
                f"back within {p['within']} candles, at most {p['age']} candles ago ({p['timeframe']} minutes)",
      lambda x, p: x != 0, timeframes=lambda p: ("1d", MINUTES[p["timeframe"]]))
def failed_breakout(s: Stock, p: dict):
    high, low = _level(s, "high", p["days"]), _level(s, "low", p["days"])
    # the 15:15 candle may be missing, see ``opportunity.WHOLE_DAY``
    if high is None or not s.today or any(q not in s.today for q in range(min(s.upto, WHOLE_DAY))):
        return None
    today = _today(s, int(p["timeframe"]))
    if not today:
        return 0
    above = None if p["side"] == "bearish" else _failure(today, high, 1, p)
    below = None if p["side"] == "bullish" else _failure(today, low, -1, p)
    found = {at: rejection for at, rejection in ((above, -1), (below, 1)) if at is not None}
    if not found or above == below or max(today) - max(found) > p["age"]:
        return 0
    return found[max(found)]


def _today(s: Stock, minutes: int) -> dict[int, tuple]:
    """Today's completed candles of ``minutes``, numbered from the open: fetched at that interval when the
    run has them, else built from whole 15-minute ones and anchored to 09:15. The last of the day may be
    shorter (15:15-15:30)."""
    if (tf := MINUTES[str(minutes)]) in s.native:
        out = {}
        for r in s.native[tf][0]:
            if r[7] and r[0].startswith(s.date):
                out[(int(r[0][11:13]) * 60 + int(r[0][14:16]) - 555) // minutes] = r[2:7]
        return out
    if minutes == CANDLE:
        return s.today
    k, out = minutes // CANDLE, {}
    for b in sorted({q // k for q in s.today}):
        slots = [q for q in range(b * k, (b + 1) * k) if q < 25]
        if all(q < s.upto for q in slots) or s.over and max(s.today) < (b + 1) * k:
            out[b] = _bar([s.today[q] for q in slots if q in s.today])[:5]
    return out


def _failure(candles: dict[int, tuple], level: float, up: int, p: dict) -> int | None:
    """The last candle that closed back inside soon enough. ``up``: 1 for a breakout above ``level``, -1 below.
    A breakout lasts until a close back inside, so one that held for long doesn't start again."""
    start = last = None
    for q, c in sorted(candles.items()):
        beyond = round(((c[1] if up > 0 else c[2]) / level - 1) * 100 * up, 9)
        if start is None and beyond > 0 and beyond >= p["min"]:
            start = q
        if (c[3] - level) * up < 0:
            if start is not None and q - start <= p["within"]:
                last = q
            start = None
    return last


# ------------------------------------------------------------------- structure
TIMEFRAMES = (("week", "Weekly"), ("day", "Daily"), ("240", "4 hours"), ("60", "1 hour"), ("30", "30 minutes"),
              ("15", "15 minutes"), ("5", "5 minutes"), ("2", "2 minutes"))


def candles(s: Stock, timeframe: str, count: int) -> list[Candle]:
    """The last ``count`` completed candles, or as many as there are. ``timeframe``: see ``TIMEFRAMES``."""
    def candle(date: str, minutes: int, c: tuple, slot: int = 0) -> Candle:
        start = datetime.combine(datetime.fromisoformat(date), SESSION_OPEN, IST) + timedelta(minutes=CANDLE * slot)
        return Candle(0, minutes, start, *c[:4], int(c[4]), True)

    tf = MINUTES[timeframe]
    if timeframe == "week" or tf in s.native or tf in ("2m", "5m"):
        from .bars import TIMEFRAMES as LENGTHS, history  # bars builds on this module
        return [Candle(0, LENGTHS[tf], datetime.fromisoformat(b.start), b.open, b.high, b.low, b.close, int(b.volume), True)
                for b in history(s, False, tf).days][-count:]
    if timeframe == "day":
        bars = _ended(s)  # today, if it is left out, is the last one
        return [candle(d, DAY_MIN, b) for (d, _), b in zip(s.memo["daily"], bars)][-count:]
    minutes, small = int(timeframe), []
    for d in sorted(s.days, reverse=True):
        small = [candle(d, CANDLE, c, q) for q, c in sorted(s.days[d].items())] + small
        if len(small) >= (count + 1) * minutes // CANDLE:
            break
    return [c for c in resample(small, minutes) if c.complete][-count:]


def pivots(s: Stock, timeframe: str, left: int, right: int, lookback: int) -> list[Pivot]:
    """Alternating swing highs and lows of the last ``lookback`` candles, only those already confirmed."""
    swings = Swings(left, right, strict=True)
    for c in candles(s, timeframe, lookback):
        swings.update(c)
    return swings.pivots


_SWINGS = (Param("timeframe", "Candles", "day", choices=TIMEFRAMES), Param("left", "Candles left of a swing", 2, 1, 20, whole=True),
           Param("right", "Candles right of a swing", 2, 1, 20, whole=True), Param("lookback", "Candles to look at", 100, 10, 250, whole=True))


@kind("market_structure", "Market structure", "The last two confirmed swing highs and lows. +1: both higher, bullish. -1: both lower, bearish. "
      "0: mixed or equal, neutral. A swing is known only once the candles to its right have completed.", "structure",
      (Param("structure", "Structure", "bullish", choices=(("bullish", "Bullish"), ("bearish", "Bearish"), ("neutral", "Neutral"))), *_SWINGS),
      lambda p: f"{p['structure'].capitalize()} structure, {dict(TIMEFRAMES)[p['timeframe']].lower()} candles, swings {p['left']}/{p['right']}",
      lambda x, p: x == {"bullish": 1, "bearish": -1, "neutral": 0}[p["structure"]], timeframes=lambda p: (MINUTES[p["timeframe"]],))
def market_structure(s: Stock, p: dict):
    found = pivots(s, p["timeframe"], p["left"], p["right"], p["lookback"])
    highs, lows = ([x.price for x in found if x.kind == k][-2:] for k in (HIGH, LOW))
    if len(highs) < 2 or len(lows) < 2:
        return None
    if highs[1] > highs[0] and lows[1] > lows[0]:
        return 1
    return -1 if highs[1] < highs[0] and lows[1] < lows[0] else 0


_METRICS = {"depth": "Pullback depth", "speed": "Speed ratio", "volume": "Volume ratio"}


def _depths(p: dict) -> None:
    if p["min_depth"] > p["max_depth"]:
        raise ValueError("the smallest depth is above the largest")


def _wave_rule(p: dict) -> str:
    out = f"{'Pullback' if p['side'] == 'either' else p['side'].capitalize() + ' pullback'} of {p['min_depth']:g}% to {p['max_depth']:g}%"
    for key, name in (("max_speed", "speed"), ("max_volume", "volume")):
        if p[key] is not None:
            out += f", {name} at most {p[key]:g}x the impulse"
    return f"{out}, {dict(TIMEFRAMES)[p['timeframe']].lower()} candles"


@kind("wave_pullback", "Wave pullback", "How much of the last confirmed impulse an open pullback has given back, and how fast and on what volume. "
      "The impulse runs between two swings in a bullish or bearish market structure. A small, slow or quiet pullback doesn't mean that the trend goes on.", "",
      (Param("side", "Trend", "either", choices=(("either", "Either"), ("bullish", "Bullish"), ("bearish", "Bearish"))),
       Param("min_depth", "Smallest pullback (% of the impulse)", 20, 0, 100), Param("max_depth", "Largest pullback (% of the impulse)", 50, 0, 100),
       Param("max_speed", "Highest speed ratio", None, 0, optional=True), Param("max_volume", "Highest volume ratio", None, 0, optional=True),
       Param("metric", "Value shown", "depth", choices=tuple(_METRICS.items())), *_SWINGS),
      _wave_rule, lambda record, p: record["passed"], _depths, timeframes=lambda p: (MINUTES[p["timeframe"]],))
def wave_pullback(s: Stock, p: dict):
    """Each phase leaves out the candle it starts from and has the one it ends with, so the candle
    of the impulse's extreme belongs to the impulse only. The pullback ends at its own extreme so far."""
    def rejected(text: str) -> dict:
        return {"value": None, "passed": False, "text": text, "reasons": [{"code": "NO_SETUP", "text": text}]}

    swings = (p["timeframe"], p["left"], p["right"], p["lookback"])
    found = pivots(s, *swings)
    if min(sum(x.kind == k for x in found) for k in (HIGH, LOW)) < 2:
        return None
    for sign, side, label in ((1, "bullish", "HH"), (-1, "bearish", "LL")):
        wave = last_impulse(found, sign) if p["side"] in ("either", side) else None  # from a higher low, or a lower high
        if wave and wave.end.label == label:
            break
    else:
        return rejected("No impulse in such a structure")

    bars = candles(s, p["timeframe"], p["lookback"])
    at = {c.start: i for i, c in enumerate(bars)}
    start, end = at[wave.start.start], at[wave.end.start]
    after = bars[end + 1:]
    if max((c.high if sign > 0 else -c.low) for c in after) > wave.end.price * sign:
        return rejected("The price went beyond the end of the impulse")
    against = [c.low if sign > 0 else -c.high for c in after]
    worst = min(against)
    if worst < wave.start.price * sign:
        return rejected("The price broke the start of the impulse")

    last = end + 1 + against.index(worst)
    depth = wave.depth(worst * sign)
    impulse, pullback = (sum(c.volume for c in bars[a + 1:b + 1]) / (b - a) for a, b in ((start, end), (end, last)))
    values = {"depth": round(depth * 100, 6), "speed": round(depth * (end - start) / (last - end), 6),
              "volume": round(pullback / impulse, 6) if impulse and pullback else None}
    if values["volume"] is None and (p["max_volume"] is not None or p["metric"] == "volume"):
        return None
    reasons = []
    if not p["min_depth"] <= values["depth"] <= p["max_depth"]:
        reasons.append({"code": "DEPTH", "text": f"Pullback of {values['depth']:.1f}%"})
    for key in ("speed", "volume"):
        if p[f"max_{key}"] is not None and values[key] > p[f"max_{key}"]:
            reasons.append({"code": key.upper(), "text": f"{_METRICS[key]} {values[key]:.2f}x"})
    x = values[p["metric"]]
    shown = f"{x:.1f}%" if p["metric"] == "depth" else f"{x:.2f}x"
    return {"value": x, "passed": not reasons, "reasons": reasons, "text": "; ".join(r["text"] for r in reasons) or f"{shown}, {side}"}


def _fall(s: Stock):
    x = change(s, {})
    return None if x is None else -x


# ranking -> (label, its unit, value; the largest comes first)
RANKS = {"turnover": ("Turnover (20 days)", "₹ cr", lambda s: turnover(s, {"days": 20})),
         "relative_volume": ("Relative volume (20 days)", "x", lambda s: relative_volume(s, {"days": 20})),
         "gain": ("Gain today", "%", lambda s: change(s, {})),
         "loss": ("Fall today", "%", _fall),
         "atr": ("Daily range (14 days)", "%", lambda s: atr(s, {"days": 14})),
         # the pipeline fills in the place: it depends on the other stocks
         "liquidity": ("Order of the liquidity scanner", "#", lambda s: 0)}


@kind("top", "Keep the top", "Ranks the stocks that are still in and keeps the first ones. Its place in the pipeline matters.", "",
      (Param("count", "How many stocks", 20, 1, 500, whole=True),
       Param("by", "Ranked by", "turnover", choices=tuple((k, v[0]) for k, v in RANKS.items()))),
      lambda p: f"Top {p['count']} by {RANKS[p['by']][0].lower()}")
def top(s: Stock, p: dict):
    return RANKS[p["by"]][2](s)


# ------------------------------------------------------------------- display
def get(kind_id) -> Kind:
    if not isinstance(kind_id, str) or kind_id not in KINDS:
        raise ValueError(f"no kind of scanner {kind_id!r}; there are {', '.join(KINDS)}")
    return KINDS[kind_id]


def describe() -> list[dict]:
    """The kinds with their settings, for a form."""
    return [{"id": k.id, "title": k.title, "about": k.about, "params": [
        {"name": p.name, "label": p.label, "default": p.default, "min": p.low, "max": p.high, "whole": p.whole,
         "optional": p.optional, "flag": p.flag, "choices": [list(c) for c in p.choices]} for p in k.params]} for k in KINDS.values()]


def text(k: Kind, x: float | dict, params: dict) -> str:
    if isinstance(x, dict):
        return x["text"]
    unit = RANKS[params["by"]][1] if k.id == "top" else k.unit
    if unit == "#":
        return f"#{x}"
    if unit == "yes":
        return "Yes" if x else "No"
    if unit == "structure":
        return {1: "+1, bullish", -1: "−1, bearish"}.get(x, "0, neutral")
    if unit == "rejection":
        return {1: "+1, back above the low", -1: "−1, back below the high"}.get(x, "0, none")
    digits = 1 if unit in ("", "x") else 0 if unit == "₹ cr" and abs(x) >= 10 else 2
    body = f"{abs(x):,.{digits}f}"
    minus = "−" if x < 0 and float(body.replace(",", "")) else ""
    return minus + {"₹": f"₹{body}", "₹ cr": f"₹{body} cr", "%": f"{body}%", "x": f"{body}x"}.get(unit, body)
