"""Candles of a scanner timeframe, as Kite gives them at that interval.

One ordered list of completed candles, numbered by the trading calendar of NIFTY so that a missing
candle shows as a gap. Nothing here knows what a candle is used for.

Where they come from: a scanner run fetches every timeframe its scanners use from Kite at that
interval (``Stock.native``, see ``opportunity_scan.Download.series``), and NIFTY's candles of the same
interval are the calendar. The 15-minute candles every run has are Kite's own 15-minute ones. Without
fetched candles (a stock built by hand, as in tests) the timeframes in ``BUILT`` are built from the
15-minute ones instead, as before; 2 and 5 minutes can't be, and then there are none. Nothing is ever
cut out of a longer candle.

Policy for fetched candles, the same for every run, live or historical:
- A candle is done once it has ended at the moment of the run (``Stock.moment``: 15:30 of a past day,
  else the time of the run). On a live run the candle still forming is kept, marked provisional, for
  scanners that ask for it; never on a past day, whose later candles Kite has already filled in.
- A candle exists where NIFTY has one; a stock without it has a gap there. Intraday candles that start
  at 15:15 or later (NSE's closing session) may be missing without a gap, as below.
- Days that are not whole sessions in the 15-minute history (Muhurat trading) are left out of daily
  and intraday calendars. Older than that history, every day Kite has counts.
- Daily candles start at 00:00 and end at 15:30, weekly ones on Monday and end on Friday at 15:30:
  a week whose Friday is a holiday is done from the next week's first run, as below.

Policy for candles built from 15-minute ones:
- Intraday candles are anchored to the session open, 09:15, like Kite's own: 30 minutes and 1 hour
  start at 09:15, 10:15, ... A candle never spans two sessions.
- The session closes at 15:30, which 30 and 60 minutes don't divide. The last candle is kept
  shortened (15:15-15:30) with its real length in ``span``. On many days of 2026 Kite has no
  15:15-15:30 candle for stocks (NSE's closing session; NIFTY still has one): then the stock's day ends
  at 15:15, the same as for whole days (``kinds.WHOLE_DAY``), and that is no gap.
- A candle exists only if the stock has every 15-minute candle that NIFTY has inside it. Otherwise
  it is missing, and the gap it leaves stops a range: no candle is made of part of its data.
- Daily candles are whole days only (``kinds.WHOLE`` candles), as for every daily kind; today once
  it is over. Weekly ones are Monday to Friday, from those days; a week with a missing day is missing.
- Completed only: an intraday candle once all its 15-minute candles have ended, a day at 15:30, a
  week after its Friday (a week whose Friday is a holiday counts from the next week's first run).
  With ``provisional`` the candle still forming is added, marked provisional.
- Age 0 is the candle that holds the moment of the run, also while it is still forming. Once the
  session is over it is the day's last candle.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..clock import IST
from ..marketdata.candles import SESSION_CLOSE, SESSION_OPEN, bucket_start
from ..timeframes import DAY_MIN, WEEK_MIN
from .kinds import CANDLE_TIMEFRAMES, WHOLE, WHOLE_DAY, Stock, _bar

TIMEFRAMES = {"2m": 2, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": DAY_MIN, "1w": WEEK_MIN}
BUILT = ("15m", "30m", "1h", "4h", "1d", "1w")  # those whole 15-minute candles can build
TITLES = dict(CANDLE_TIMEFRAMES)
NAMES = {"2m": "2-minute", "5m": "5-minute", "15m": "15-minute", "30m": "30-minute", "1h": "1-hour", "4h": "4-hour",
         "1d": "daily", "1w": "weekly"}
BASE, SLOTS = 15, 25  # 15-minute candles, 25 of them from 09:15 to 15:30
CLOSING = "15:15"     # intraday candles from here on may be missing for a stock without a gap


@dataclass(frozen=True)
class Bar:
    key: str                   # the date; Monday of a week; 'YYYY-MM-DDTHH:MM', the start, intraday
    open: float
    high: float
    low: float
    close: float
    volume: float
    provisional: bool = False
    start: str = ""            # ISO time of its first minute
    end: str = ""              # ISO time it ended, or ends: 15:15 or 15:30 for the last of a day
    span: float = 1            # how long it is: minutes intraday, trading sessions for days and weeks
    parts: tuple = ()          # built ones: its 15-minute candles, (date, slot, (open, high, low, close, volume))
    parts_ok: bool = True      # all of them are there


@dataclass
class History:
    days: list[Bar]              # the candles, oldest first ("days" from when they were all daily)
    sessions: dict[str, int]     # key -> place in the trading calendar
    today: int                   # place of the candle that holds the moment of the run: age 0
    final: bool                  # that candle is in ``days``: completed, or provisional
    gaps: set[int] = field(default_factory=set)  # indices whose candle before is missing
    timeframe: str = "1d"

    def age(self, i: int) -> int:
        return self.today - self.sessions[self.days[i].key]


def clock(day: str, slot: int) -> str:
    """ISO time at which 15-minute candle ``slot`` of ``day`` starts."""
    minutes = 9 * 60 + 15 + BASE * slot
    return f"{day}T{minutes // 60:02d}:{minutes % 60:02d}:00+05:30"


def over(s: Stock) -> bool:
    """The day of the run is over: 15:30 of it has passed at the moment the run looks at."""
    return s.market is None or f"{s.market.as_of.astimezone(IST):%Y-%m-%dT%H:%M}" >= f"{s.date}T15:30"


def history(s: Stock, provisional: bool, timeframe: str = "1d") -> History:
    """Completed candles of ``timeframe``; built once per stock and run, so scanners share them."""
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"no {timeframe} candles; use one of {', '.join(TIMEFRAMES)}")
    key = f"bars:{timeframe}"
    if key not in s.memo:
        if timeframe in s.native:
            build = _native
        elif timeframe not in BUILT:
            build = _none
        else:
            build = _daily if timeframe == "1d" else _weekly if timeframe == "1w" else _intraday
        s.memo[key] = build(s, timeframe)
    bars, calendar, today_key, forming = s.memo[key]
    bars = list(bars)
    if provisional and forming is not None and (not bars or bars[-1].key != today_key):
        bars.append(forming)
    sessions = {k: i for i, k in enumerate(calendar)}
    bars = [b for b in bars if b.key in sessions]
    final = bool(bars) and bars[-1].key == today_key
    gaps = {i for i in range(1, len(bars)) if sessions[bars[i].key] - sessions[bars[i - 1].key] != 1}
    return History(bars, sessions, sessions[today_key], final, gaps, timeframe)


# ---------------------------------------------------------------- builders
# Each returns (completed bars, calendar of keys ending with the candle of age 0, its key, the forming bar or None).

def _key(start: str, timeframe: str) -> str:
    if timeframe == "1d":
        return start[:10]
    return _monday(start[:10]) if timeframe == "1w" else start[:16]


def _regular(s: Stock):
    """Whether a day counts for daily and intraday calendars: a whole session in the 15-minute history,
    or older than it."""
    first = min(s.index) if s.index else None

    def check(day: str) -> bool:
        return day == s.date or first is None or day < first or len(s.index.get(day, ())) >= WHOLE
    return check


def _span(s: Stock, start: str, end: str, timeframe: str) -> float:
    if timeframe == "1d":
        return 1
    if timeframe == "1w":
        days = [d for d in s.index if start[:10] <= d <= end[:10] and len(s.index[d]) >= WHOLE]
        return len(days) or 5
    a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
    return (b - a).total_seconds() / 60


def _native(s: Stock, timeframe: str):
    rows, index = s.native[timeframe]
    regular, weekly = _regular(s), timeframe == "1w"
    mine = {_key(r[0], timeframe): r for r in rows}
    calendar = []
    for r in index:
        if not r[7] or not (weekly or regular(r[0][:10])):
            continue
        k = _key(r[0], timeframe)
        optional = TIMEFRAMES[timeframe] < DAY_MIN and r[0][11:16] >= CLOSING
        if optional and k not in mine:
            continue  # the closing session: the stock's day ends before it
        calendar.append(k)
    reference = _reference(s, timeframe, index, calendar)
    if not calendar or calendar[-1] != reference:
        calendar.append(reference)
    known = set(calendar)

    def bar(r: tuple, provisional: bool) -> Bar:
        return Bar(_key(r[0], timeframe), *r[2:7], provisional, r[0], r[1], _span(s, r[0], r[1], timeframe))

    bars = [bar(r, False) for r in rows if r[7] and _key(r[0], timeframe) in known]
    forming = next((bar(r, True) for r in rows if not r[7] and _key(r[0], timeframe) == reference), None)
    return bars, calendar, reference, forming


def _reference(s: Stock, timeframe: str, index: list, calendar: list[str]) -> str:
    """Key of the candle that holds the moment of the run, or the day's last once the session is over."""
    if timeframe == "1d":
        return s.date
    if timeframe == "1w":
        return _monday(s.date)
    forming = [r for r in index if not r[7] and r[0].startswith(s.date)]
    if forming:
        return _key(forming[-1][0], timeframe)
    at = datetime.fromisoformat(s.moment)
    start = bucket_start(at, TIMEFRAMES[timeframe], SESSION_OPEN, SESSION_CLOSE) if at.date().isoformat() == s.date else None
    if start is not None:
        return f"{start.astimezone(IST):%Y-%m-%dT%H:%M}"
    today = [k for k in calendar if k.startswith(s.date)]
    return today[-1] if today else clock(s.date, 0)[:16]


def _none(s: Stock, timeframe: str):
    """2 and 5 minutes without fetched candles: none."""
    reference = clock(s.date, 0)[:16]
    return [], [reference], reference, None

def _parts(s: Stock, day: str, slots=None) -> tuple:
    candles = s.days.get(day, {})
    return tuple((day, q, candles[q]) for q in sorted(candles) if slots is None or q in slots)


def _whole(s: Stock, day: str) -> bool:
    """Every 15-minute candle of the day until 15:15 is there (the closing candle may be missing)."""
    candles = s.days.get(day, {})
    expected = [q for q in s.index.get(day, range(WHOLE_DAY)) if q < WHOLE_DAY] if s.index else range(WHOLE_DAY)
    return all(q in candles for q in expected)


def _day_bar(s: Stock, day: str, bar: tuple, provisional: bool = False) -> Bar:
    candles = s.days.get(day, {})
    last = max(candles) if candles else SLOTS - 1
    return Bar(day, *bar[:5], provisional=provisional, start=clock(day, 0), end=clock(day, last + 1), span=1,
               parts=_parts(s, day), parts_ok=_whole(s, day))


def _calendar_days(s: Stock) -> list[str]:
    """Trading days before the day of the run: NIFTY's whole days, or the stock's own without an index."""
    if s.index:
        return [d for d in sorted(s.index) if d < s.date and len(s.index[d]) >= WHOLE]
    return [d for d, _ in s.memo["daily"] if d < s.date]


def _daily(s: Stock, timeframe: str):
    done = over(s)
    s.daily()  # whole days only, today once its candles are in
    bars = [_day_bar(s, d, b) for d, b in s.memo["daily"] if d < s.date or (d == s.date and done)]
    forming = _day_bar(s, s.date, _bar(list(s.today.values())), provisional=True) if s.today else None
    return bars, [*_calendar_days(s), s.date], s.date, forming


def _monday(day: str) -> str:
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


def _weekly(s: Stock, timeframe: str):
    s.daily()
    whole = dict(s.memo["daily"])
    done = over(s)
    days = _calendar_days(s) + ([s.date] if done and s.date in whole else [])
    weeks: dict[str, list[str]] = {}
    for d in days:
        weeks.setdefault(_monday(d), []).append(d)
    current = _monday(s.date)
    complete = done and date.fromisoformat(s.date).weekday() == 4  # after Friday's close

    def week(monday: str, members: list[str], provisional: bool, today: tuple | None = None) -> Bar | None:
        bars = [whole[d] for d in members if d in whole]
        if len(bars) < len(members):
            return None  # a day of it is missing
        if today:
            bars.append(today)
        if not bars:
            return None
        members = members + ([s.date] if today else [])
        o, h, l, c, v = _bar([b[:5] for b in bars])[:5]
        parts = tuple(p for d in members for p in _parts(s, d))
        return Bar(monday, o, h, l, c, v, provisional, clock(members[0], 0), clock(members[-1], SLOTS), len(members),
                   parts, all(_whole(s, d) for d in members))

    bars = [b for m, ds in sorted(weeks.items()) if (m < current or (m == current and complete))
            and (b := week(m, ds, False))]
    forming = None
    if not complete:
        earlier = [d for d in weeks.get(current, []) if d < s.date]
        forming = week(current, earlier, True, _bar(list(s.today.values())) if s.today else None)
    calendar = sorted(m for m in weeks if m < current) + [current]
    return bars, calendar, current, forming


def _intraday(s: Stock, timeframe: str):
    k = TIMEFRAMES[timeframe] // BASE
    done = over(s)
    s.daily()  # the calendar without an index
    days = _calendar_days(s) + [s.date]
    calendar, bars = [], []
    reference = forming = None
    for d in days:
        candles = s.days.get(d, {})
        expected = sorted(s.index[d]) if s.index and d in s.index else sorted(candles)
        # the closing candle only if the stock has one: on many days of 2026 stocks had none after 15:15
        expected = [q for q in expected if q < WHOLE_DAY or q in candles]
        if d == s.date:
            expected = [q for q in expected if q < s.upto]
        buckets: dict[int, list[int]] = {}
        for q in expected:
            buckets.setdefault(q // k, []).append(q)
        for b, slots in sorted(buckets.items()):
            nominal = range(b * k, min((b + 1) * k, SLOTS))
            if d == s.date and not all(q < s.upto for q in nominal) and not done:
                continue  # still forming: see below
            key = clock(d, b * k)[:16]
            calendar.append(key)
            if all(q in candles for q in slots):
                rows = [candles[q] for q in slots]
                o, h, l, c, v = _bar(rows)[:5]
                bars.append(Bar(key, o, h, l, c, v, False, clock(d, b * k), clock(d, max(slots) + 1), BASE * len(slots),
                                _parts(s, d, set(slots)), True))
        if d == s.date:
            if done:
                reference = calendar[-1] if calendar and calendar[-1].startswith(d) else None
            else:
                b = s.upto // k  # the candle holding the moment of the run
                reference = clock(d, b * k)[:16]
                calendar.append(reference)
                slots = [q for q in sorted(candles) if b * k <= q < s.upto]
                if slots:
                    o, h, l, c, v = _bar([candles[q] for q in slots])[:5]
                    forming = Bar(reference, o, h, l, c, v, True, clock(d, b * k), clock(d, max(slots) + 1),
                                  BASE * len(slots), _parts(s, d, set(slots)), True)
    if reference is None:  # no candle on the day of the run
        reference = clock(s.date, 0)[:16]
        calendar.append(reference)
    return bars, calendar, reference, forming


# ----------------------------------------------------------- volume candles
def available(s: Stock | None = None) -> tuple[str, ...]:
    """Timeframes there are candles of: every one on a scanner run (it fetches what its scanners need),
    else those built from 15-minute candles and those fetched for ``s``."""
    if s is None:
        return tuple(TIMEFRAMES)
    return tuple(tf for tf in TIMEFRAMES if tf in BUILT or tf in s.native)


def analysis_timeframe(timeframe: str, preferred: tuple[str, ...], within: tuple[str, ...] = BUILT) -> str:
    """The first preferred timeframe there are candles of (``within``), else the nearest shorter one, else
    the scanner's own."""
    for tf in preferred:
        if tf in within and TIMEFRAMES[tf] < TIMEFRAMES[timeframe]:
            return tf
    shorter = [tf for tf in within if TIMEFRAMES[tf] < TIMEFRAMES[timeframe]]
    return max(shorter, key=TIMEFRAMES.get) if shorter else timeframe


def inside(s: Stock, bar: Bar, timeframe: str) -> tuple[list[tuple], bool]:
    """The candles of ``timeframe`` that make up ``bar``, (open, high, low, close, volume), and whether all
    of them are there: none of the calendar's candles inside it is missing."""
    h = history(s, False, timeframe)
    n = 10 if TIMEFRAMES[timeframe] >= DAY_MIN else 16
    lo, hi = bar.start[:n], bar.end[:n]
    within = (lambda k: lo <= k <= hi) if n == 10 else (lambda k: lo <= k < hi)
    rows = [(b.open, b.high, b.low, b.close, b.volume) for b in h.days if within(b.key)]
    reference = next(k for k, i in h.sessions.items() if i == h.today)
    expected = [k for k in h.sessions if within(k) and (k != reference or h.final)]
    return rows, bool(rows) and len(rows) == len(expected)


def regroup(parts: tuple, timeframe: str) -> list[tuple]:
    """15-minute candles as candles of a longer timeframe, (open, high, low, close, volume), in order."""
    if timeframe == "15m":
        return [c for _, _, c in parts]
    if timeframe not in BUILT:
        raise ValueError(f"{timeframe} candles can't be built from 15-minute ones")
    k = TIMEFRAMES[timeframe] // BASE
    groups: dict[tuple, list[tuple]] = {}
    for d, q, c in parts:
        key = (d,) if TIMEFRAMES[timeframe] >= DAY_MIN else (d, q // k)
        if timeframe == "1w":
            key = (_monday(d),)
        groups.setdefault(key, []).append(c)
    return [_bar(g)[:5] for _, g in sorted(groups.items())]
