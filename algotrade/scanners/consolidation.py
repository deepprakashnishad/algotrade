"""Consolidation Opportunity Scanner: a range of 8 to 30 candles, and a fresh breakout, breakdown or
liquidity sweep of it that is still close to its level. See docs/scanners.md.

One engine for every timeframe: it works on an ordered list of completed candles (``bars.history``)
and never asks what a candle is. Daily candles are the default; on them a candle is a session.

A description of the price, not an entry signal: it places no order and the trading loop doesn't use it.
The defaults are starting points for research, not tested or optimized limits.

Timing, so that nothing is seen before it happened:
- A candle counts once it is over. With ``provisional`` the candle still forming is used too, and
  every signal it makes is marked provisional.
- The range, its ATR and its volume use only the candles before the first candle that went beyond
  it. They stay frozen from then on.
- Age counts candles of the trading calendar: the candle holding the moment of the run is 0, the one
  before is 1. Nights, weekends and holidays are no candles.

Words used here:
- event: the first candle whose high or low goes beyond the range.
- confirmation: the candle that makes it a signal. A breakout's own close, or the close back
  inside that turns a breach into a sweep.
- level: the boundary the signal is about. Resistance for a bullish breakout and a bearish
  sweep, support for the other two.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta

from ..clock import to_ist
from ..indicators import WilderDMI
from .bars import BUILT, NAMES, TIMEFRAMES, TITLES, Bar, History, analysis_timeframe, available, history, inside, regroup
from .kinds import Market, Param, Stock, kind

UP, DOWN = 1, -1
TYPES = {"breakout": ("Bullish breakout", UP), "breakdown": ("Bearish breakdown", DOWN),
         "bullish_sweep": ("Bullish liquidity sweep", UP), "bearish_sweep": ("Bearish liquidity sweep", DOWN)}
STATUS = {"consolidation": "Consolidation detected", "breached": "Boundary breached", "breakout": "Breakout confirmed",
          "breakdown": "Breakdown confirmed", "failed_breakout": "Failed breakout confirmed",
          "failed_breakdown": "Failed breakdown confirmed", "invalidated": "Invalidated", "extended": "Extended",
          "expired": "Expired", "ambiguous": "Ambiguous: beyond both boundaries", "none": "No consolidation"}
SORTS = {"distance": "Distance from the level", "duration": "Longest consolidation", "dominance": "Volume dominance with the signal",
         "volume": "Confirmation volume"}
NEUTRAL, STRONG = 10, 25          # dominance score bands
NEAR, VERY_NEAR, FAR = 0.5, 0.25, 1.0
USUAL = 20                         # candles behind the confirmation volume ratio
# the timeframe volume pressure is estimated from, first choice first; see bars.analysis_timeframe
VOLUME = {"2m": ("1m",), "5m": ("1m", "2m"), "15m": ("1m", "5m"), "30m": ("5m",), "1h": ("5m", "15m"), "4h": ("15m",),
          "1d": ("15m",), "1w": ("1h", "1d")}
Day = Bar  # its old name
STALE = timedelta(seconds=60)      # an older quote no longer tells the price


# --------------------------------------------------------------------- data
@dataclass
class Event:
    """What happened after one range: the first session beyond it, and the signal it became."""
    e: int                       # index of the first session beyond the range
    start: int                   # index of the range's first session
    support: float
    resistance: float
    atr: float
    side: int                    # UP: went above the resistance first, DOWN: below the support
    status: str                  # key of STATUS
    signal: str | None = None    # key of TYPES
    confirmed: int | None = None     # for an ambiguous event: its last session beyond
    ended: int | None = None     # the session that invalidated it
    extreme: float | None = None
    penetration: float | None = None  # in ATR

    @property
    def active(self) -> bool:
        return self.signal is not None and self.ended is None

    def blocks(self, start: int, at: int) -> bool:
        """Whether a range of sessions ``start`` to ``at - 1`` holds sessions of this signal, from its first
        session beyond the range to its confirmation, while it was still valid. Such a range would turn
        the candles after a breakout, or the second candle of a sweep, into an event of their own.

        A sweep holds them only until its close back inside: from then on the price is in the range
        again and its candles are part of it, so a later breakout, or a breakdown below the sweep's
        low, is a new event. A breakout holds them while it is valid: the candles after it are the
        same move."""
        holds = self.signal is not None or self.status == "ambiguous"  # an ambiguous one is still one event
        if not (holds and self.e < at and self.confirmed >= start):
            return False
        if self.signal in ("bullish_sweep", "bearish_sweep"):
            return at <= self.confirmed
        return self.ended is None or self.ended >= at


def atrs(days: list[Day], n: int) -> list[float | None]:
    """Wilder's ATR after each candle, of the scanner's timeframe. Like the daily kinds, only after five lengths of history."""
    dmi, out = WilderDMI(n), []
    for i, d in enumerate(days):
        x = dmi.update(d.high, d.low, d.close)[3]
        out.append(x if i + 1 >= 5 * n else None)
    return out


def efficiency(closes: list[float]) -> float:
    """|last - first| / sum of |changes|: 0 for sideways, 1 for a straight line."""
    path = sum(abs(b - a) for a, b in zip(closes, closes[1:]))
    return abs(closes[-1] - closes[0]) / path if path > 0 else 0.0


# ------------------------------------------------------------------ detection
def lifecycle(h: History, e: int, start: int, support: float, resistance: float, atr: float, p: dict) -> Event | None:
    """What became of the first session beyond a range, from what is known now. None: it never went beyond."""
    days, last = h.days, len(h.days) - 1
    first = days[e]
    up, down = first.high > resistance, first.low < support
    if not up and not down:
        return None
    ev = Event(e, start, support, resistance, atr, UP if up else DOWN, "breached")
    if up and down:
        ev.status, ev.confirmed = "ambiguous", e
        return ev
    sign = ev.side
    level, other = (resistance, support) if sign == UP else (support, resistance)

    def beyond(x: float) -> float:  # > 0: outside the range on the side of the event
        return (x - level) * sign

    def far(d: Day) -> bool:        # reaches past the other boundary too
        return (d.low < support) if sign == UP else (d.high > resistance)

    # the penetration lasts until the first close that isn't beyond the level
    j = e
    while beyond(days[j].close) > 0 and j < last:
        if j + 1 in h.gaps:
            return ev  # a missing session: what happened next can't be told
        j += 1
    back = beyond(days[j].close) <= 0
    phase = days[e:j + 1]
    extreme = max(d.high for d in phase) if sign == UP else min(d.low for d in phase)
    ev.extreme = extreme
    ev.penetration = beyond(extreme) / atr
    if any(far(d) for d in phase):
        ev.status, ev.confirmed = "ambiguous", j  # reserves its sessions, see ``Event.blocks``
        return ev
    breakout = beyond(first.close) > p["min_close_atr"] * atr  # strictly more, as specified
    if breakout:
        ev.signal, ev.confirmed, ev.status = ("breakout" if sign == UP else "breakdown"), e, ("breakout" if sign == UP else "breakdown")
    if not back:
        return ev  # still beyond: a breakout, or a breach that closed too close to the level to be one
    reclaim = days[j].close
    inside = (reclaim < level) if sign == UP else (reclaim > level)
    inside = inside and (reclaim >= other if sign == UP else reclaim <= other)
    if inside and j - e <= p["reclaim_sessions"] and ev.penetration >= p["min_sweep_atr"]:
        ev.signal = "bearish_sweep" if sign == UP else "bullish_sweep"
        ev.status = "failed_breakout" if sign == UP else "failed_breakdown"
        ev.confirmed, ev.ended = j, None
        for k in range(j + 1, last + 1):  # a sweep holds while every close stays inside the range
            if k in h.gaps or not support <= days[k].close <= resistance:
                ev.ended, ev.status = k, "invalidated"
                break
        return ev
    if breakout:
        ev.ended, ev.status = j, "invalidated"  # closed back inside: no longer a breakout
        return ev
    return ev  # a wick, or not deep enough for a sweep: a breach and nothing more


def scan(h: History, p: dict) -> tuple[list[Event], Event | None]:
    """Signals, oldest first, and the range that is forming now if there is one.

    For each session, the longest valid range that it goes beyond decides what it is: a breach of it
    that is no signal is not tried again on a shorter range with a lower level. A range may not hold the sessions of a signal that was still valid then, so
    the candles after a breakout are not new breakouts, and overlapping ranges give one signal."""
    days, n = h.days, len(h.days)
    atr = atrs(days, p["atr_period"])
    closes = [d.close for d in days]
    lo, hi = p["min_sessions"], p["max_sessions"]
    # far enough back for ranges that hold any signal that can still be fresh
    begin = max(1, n - (p["fresh_sessions"] + p["reclaim_sessions"] + 3 * hi + 5))
    events: list[Event] = []

    def window(e: int, length: int) -> tuple[float, float] | None:
        a = e - length
        if a < 0 or atr[e - 1] is None or any(i in h.gaps for i in range(a + 1, e + 1)):
            return None
        if any(x.blocks(a, e) for x in events):
            return None
        part = days[a:e]
        support, resistance = min(d.low for d in part), max(d.high for d in part)
        if resistance - support > p["max_width_atr"] * atr[e - 1]:
            return None
        if p["max_efficiency"] is not None and efficiency(closes[a:e]) > p["max_efficiency"]:
            return None
        return support, resistance

    for e in range(begin, n):
        for length in range(hi, lo - 1, -1):  # the longest first
            found = window(e, length)
            if found is None:
                continue
            ev = lifecycle(h, e, e - length, *found, atr[e - 1], p)
            if ev is not None:  # also without a signal: kept to tell what happened
                events.append(ev)
                break
    forming = None
    for length in range(hi, lo - 1, -1):
        e = n  # a range that ends with the last session, with nothing beyond it yet
        if n - length >= 0 and atr[n - 1] is not None and not any(i in h.gaps for i in range(n - length + 1, n)):
            part = days[n - length:]
            s, r = min(d.low for d in part), max(d.high for d in part)
            if r - s <= p["max_width_atr"] * atr[n - 1] and (p["max_efficiency"] is None or efficiency(closes[n - length:]) <= p["max_efficiency"]) \
                    and not any(x.blocks(n - length, e) for x in events):
                forming = Event(n, n - length, s, r, atr[n - 1], 0, "consolidation")
                break
    return events, forming


# --------------------------------------------------------------------- volume
def dominance_class(score: float | None) -> str | None:
    if score is None:
        return None
    if score > STRONG:
        return "Strong bullish"
    if score > NEUTRAL:
        return "Moderate bullish"
    if score >= -NEUTRAL:
        return "Neutral"
    return "Moderate bearish" if score >= -STRONG else "Strong bearish"


def pressure(rows: list[tuple]) -> float | None:
    """Volume-weighted close position, -100 to +100. A candle without a range counts as neutral."""
    volume = sum(r[4] for r in rows)
    if volume <= 0:
        return None
    return 100 * sum((2 * c - h - l) / (h - l) * v if h > l else 0.0 for _, h, l, c, v in rows) / volume


def zone_of(row: tuple, support: float, resistance: float) -> str:
    third = (resistance - support) / 3
    typical = (row[1] + row[2] + row[3]) / 3
    if third <= 0 or support + third <= typical < support + 2 * third:
        return "middle"
    return "lower" if typical < support + third else "upper"


def units(timeframe: str, n: int | None = None) -> str:
    """What a candle is called: a session on daily candles."""
    one, many = {"1d": ("session", "sessions"), "1w": ("week", "weeks")}.get(timeframe, ("candle", "candles"))
    return many if n is None or n != 1 else one


def volume(bars: list[Bar], support: float, resistance: float, p: dict, timeframe: str = "1d", s: Stock | None = None) -> dict:
    """Estimated pressure and where the volume was, from the range's candles of a shorter timeframe
    (``VOLUME``), or its own candles if those are not all there. Estimates from candle shapes, not
    real buy and sell volume. Only candles of the range itself."""
    out = {"volume_timeframe": None, "volume_data_quality": None, "dominance_score": None, "dominance_class": None,
           "bullish_pressure_pct": None, "bearish_pressure_pct": None, "zones": None,
           "support_rejections": None, "resistance_rejections": None, "absorption": None}
    if not (p["volume_dominance"] or p["volume_distribution"]):
        return out
    tf = analysis_timeframe(timeframe, VOLUME[timeframe], available(s) if s is not None else BUILT)
    many = {"1d": "days", "1w": "weeks"}.get(timeframe, "candles")
    # candles fetched at their own interval are looked up by time; built ones carry their 15-minute parts
    fetched = s is not None and tf != timeframe and (timeframe in s.native or tf in s.native)
    got = [inside(s, b, tf) for b in bars] if fetched else []
    missing = [b for b, (_, ok) in zip(bars, got) if not ok] if fetched else [b for b in bars if not b.parts_ok]
    if tf == timeframe:
        rows = [(b.open, b.high, b.low, b.close, b.volume) for b in bars]
        out["volume_timeframe"] = timeframe
        out["volume_data_quality"] = f"{NAMES[tf]} candles themselves: no shorter candles are kept"
    elif missing:
        rows = [(b.open, b.high, b.low, b.close, b.volume) for b in bars]
        out["volume_timeframe"] = "daily" if timeframe == "1d" else timeframe
        out["volume_data_quality"] = f"{NAMES[tf]} candles incomplete on {len(missing)} of {len(bars)} {many}, so {NAMES[timeframe]} candles are used"
    else:
        rows = [r for part, _ in got for r in part] if fetched else [r for b in bars for r in regroup(b.parts, tf)]
        out["volume_timeframe"] = tf
        out["volume_data_quality"] = f"complete: {len(rows)} candles over {len(bars)} {many}"
    if any(not all(math.isfinite(x) for x in r) or r[4] < 0 for r in rows) or sum(r[4] for r in rows) <= 0:
        out["volume_data_quality"] = "no usable volume"
        return out
    if p["volume_dominance"]:
        score = pressure(rows)
        out |= {"dominance_score": score, "dominance_class": dominance_class(score),
                "bullish_pressure_pct": None if score is None else (100 + score) / 2,
                "bearish_pressure_pct": None if score is None else (100 - score) / 2}
    if p["volume_distribution"]:
        groups: dict[str, list[tuple]] = {"upper": [], "middle": [], "lower": []}
        for r in rows:
            groups[zone_of(r, support, resistance)].append(r)
        total = sum(r[4] for r in rows)
        out["zones"] = {z: {"volume_pct": 100 * sum(r[4] for r in g) / total, "pressure": pressure(g)} for z, g in groups.items()}
        third = (resistance - support) / 3
        # touches of the outer thirds that closed back out of them; no absorption label without approved rules
        out["support_rejections"] = sum(1 for d in bars if d.low < support + third and d.close >= support + third)
        out["resistance_rejections"] = sum(1 for d in bars if d.high >= resistance - third and d.close < resistance - third)
    return out


def volume_ratio(bars: list[Bar], i: int) -> float | None:
    """Volume of candle ``i`` against the average of the ``USUAL`` candles before it, per minute (per
    session for days and weeks), so that a shortened closing candle or a short week is not compared
    as if it were as long as the others. On daily candles every span is 1: plain volumes."""
    usual = bars[max(0, i - USUAL):i]
    rates = [b.volume / b.span for b in usual]
    if len(rates) < USUAL or sum(rates) <= 0:
        return None
    return bars[i].volume / bars[i].span / (sum(rates) / USUAL)


def alignment(direction: int, score: float | None) -> str | None:
    if score is None:
        return None
    if -NEUTRAL <= score <= NEUTRAL:
        return "Neutral"
    return "Aligned" if (score > 0) == (direction > 0) else "Conflicting"


def proximity(distance: float) -> str:
    if distance <= VERY_NEAR:
        return "Very near"
    if distance <= NEAR:
        return "Near"
    return "Moderately extended" if distance <= FAR else "Highly extended"


# --------------------------------------------------------------------- price
def latest(s: Stock, p: dict) -> tuple[float | None, str | None, str]:
    """(price, its time, where it came from). A live quote only if asked for, fresh and valid."""
    market = s.market
    if p["live_price"] and market and market.quotes and not market.historical and (q := market.quotes.get(s.symbol)):
        try:
            price, stamp = float(q["last_price"]), to_ist(q.get("last_trade_time") or q["timestamp"])
            if math.isfinite(price) and price > 0 and abs((market.quoted_at or market.as_of) - stamp) <= STALE:
                return price, stamp.isoformat(timespec="seconds"), "live quote"
        except (KeyError, TypeError, ValueError, AttributeError):
            pass
    if not s.today:
        return None, None, "none"
    end, price, tf = s.last
    return price, end, f"last completed {NAMES[tf]} candle"


# ------------------------------------------------------------------- scanner
def _timeframes(p: dict) -> tuple[str, ...]:
    """Its own candles, and the shorter ones volume is estimated from."""
    tf = p["timeframe"]
    if p["volume_dominance"] or p["volume_distribution"]:
        return tf, analysis_timeframe(tf, VOLUME[tf], available())
    return (tf,)


def _check(p: dict) -> None:
    if p["min_sessions"] > p["max_sessions"]:
        raise ValueError("the shortest consolidation is longer than the longest")
    if not any(p[t] for t in TYPES):
        raise ValueError("choose at least one signal type")
    if p["min_dominance"] != "any" or p["alignment"] != "any":
        if not p["volume_dominance"]:
            raise ValueError("filtering by volume dominance needs the volume dominance analysis on")
    if p["timeframe"] not in TIMEFRAMES:
        raise ValueError(f"no {p['timeframe']} candles; use one of {', '.join(TIMEFRAMES)}")


def _rule(p: dict) -> str:
    types = [TYPES[t][0].replace("Bullish ", "bullish ").replace("Bearish ", "bearish ") for t in TYPES if p[t]]
    eff = f", efficiency at most {p['max_efficiency']:g}" if p["max_efficiency"] is not None else ""
    extra = "".join(f", {x}" for x, on in (("NR7 before the event", p["require_nr7"]),
                                           (f"breakout volume at least {p['volume_ratio']:g}x", p["require_volume"]),
                                           ("provisional from today's candle", p["provisional"])) if on)
    tf, many = p["timeframe"], units(p["timeframe"])
    head = "" if tf == "1d" else f"{TITLES[tf]} candles: "
    return (f"{head}Consolidation of {p['min_sessions']}–{p['max_sessions']} {many}, at most {p['max_width_atr']:g} ATR wide{eff}; "
            f"{', '.join(types)} confirmed in the last {p['fresh_sessions']} {many}, within {p['max_distance_atr']:g} ATR of the level{extra}")


def _order(records: dict[str, dict], p: dict) -> list[str]:
    """Nearest first, then the newest, then by name. Other sorts put the largest first."""
    def key(s: str):
        r = records[s]
        if p["sort_by"] == "distance":
            return (r["distance_atr"], r["signal_age"], s)
        x = {"duration": r["consolidation_sessions"], "volume": r["confirmation_volume_ratio"],
             "dominance": None if r["dominance_score"] is None else r["dominance_score"] * r["direction_sign"]}[p["sort_by"]]
        return (x is None, -(x or 0), r["distance_atr"], r["signal_age"], s)
    return sorted(records, key=key)


def _warnings(records: dict[str, dict], p: dict, market: Market) -> list[str]:
    out, tf = [], p["timeframe"]
    quality = {r["symbol"]: r["volume_data_quality"] or "" for r in records.values()}
    if names := sorted(s for s, q in quality.items() if " candles incomplete" in q):
        shorter = quality[names[0]].split(" candles incomplete")[0]
        out.append(f"Volume estimated from {NAMES[tf]} candles, {shorter} ones incomplete: {', '.join(names)}.")
    if any("themselves" in q for q in quality.values()):
        out.append(f"Volume pressure is estimated from the {NAMES[tf]} candles themselves: shorter candles are not kept.")
    if TIMEFRAMES[tf] < TIMEFRAMES["1d"] and records:
        out.append("Intraday: the confirmation volume ratio compares with the 20 candles before, which can lie at other "
                   "times of day; the first and last candles of a session usually trade more. Volumes are compared per minute, "
                   "so the shortened closing candle counts at its real length.")
    if p["provisional"] and any(r["provisional"] for r in records.values()):
        out.append("Some signals come from an unfinished candle and are provisional: they can change before it ends.")
    if names := sorted(r["symbol"] for r in records.values() if r["data"] == "gap"):
        out.append(f"A {NAMES[tf]} candle is missing, so signals can't be judged: {', '.join(names)}.")
    return out


def _sign(signal: str) -> int:
    return TYPES[signal][1]


@kind("consolidation", "Consolidation Opportunity Scanner",
      "Stocks that moved sideways for 8 or more candles of the chosen timeframe (sessions on daily candles) and, in "
      "the last two, broke out of that range, broke down, or swept a boundary and closed back inside, and are still "
      "close to that level. With the estimated volume pressure and where the volume was inside the range. A "
      "description of the price, not an entry signal; the defaults are starting points, not tested limits.", "",
      (Param("timeframe", "Timeframe", "1d", choices=tuple(TITLES.items())),
       Param("min_sessions", "Shortest consolidation (candles; sessions on Daily)", 8, 2, 250, whole=True),
       Param("max_sessions", "Longest consolidation (candles)", 30, 2, 250, whole=True),
       Param("atr_period", "ATR length (candles)", 14, 2, 50, whole=True),
       Param("max_width_atr", "Widest consolidation (ATR)", 4, 0),
       Param("max_efficiency", "Highest price efficiency (0 sideways, 1 straight)", 0.35, 0, 1, optional=True),
       Param("fresh_sessions", "Signal fresh for (candles, the current one included)", 2, 1, 20, whole=True),
       Param("min_close_atr", "Breakout close beyond the level by more than (ATR)", 0.05, 0),
       Param("min_sweep_atr", "Sweep beyond the level by at least (ATR)", 0.10, 0),
       Param("reclaim_sessions", "Sweep back inside within (candles after it)", 2, 0, 10, whole=True),
       Param("max_distance_atr", "Farthest from the level now (ATR)", 0.5, 0),
       Param("breakout", "Bullish breakouts", True, flag=True),
       Param("breakdown", "Bearish breakdowns", True, flag=True),
       Param("bullish_sweep", "Bullish liquidity sweeps (failed breakdowns)", True, flag=True),
       Param("bearish_sweep", "Bearish liquidity sweeps (failed breakouts)", True, flag=True),
       Param("volume_dominance", "Volume dominance analysis", True, flag=True),
       Param("volume_distribution", "Volume distribution analysis", True, flag=True),
       Param("min_dominance", "Volume dominance at least", "any",
             choices=(("any", "Any, no filter"), ("moderate", "Moderate (beyond ±10)"), ("strong", "Strong (beyond ±25)"))),
       Param("alignment", "Volume and signal", "any",
             choices=(("any", "Any, no filter"), ("aligned", "Aligned only"), ("not_conflicting", "Aligned or neutral"))),
       Param("require_nr7", "NR7 just before the event", False, flag=True),
       Param("require_volume", "Breakout or breakdown volume confirmation", False, flag=True),
       Param("volume_ratio", "Confirmation volume at least (times the 20-candle average)", 1.5, 0),
       Param("provisional", "Provisional signals from the unfinished candle", False, flag=True),
       Param("live_price", "Live price from a Kite quote", False, flag=True),
       Param("sort_by", "Order", "distance", choices=tuple(SORTS.items()))),
      _rule, lambda record, p: record["passed"], _check, records=True, order=_order,
      quotes=lambda p: p["live_price"], warnings=_warnings, timeframes=lambda p: _timeframes(p))
def consolidation(s: Stock, p: dict) -> dict:
    reasons: list[dict] = []

    def reject(code: str, text: str) -> None:
        reasons.append({"code": code, "text": text})

    price, stamp, source = latest(s, p)
    h = history(s, p["provisional"], p["timeframe"])
    tf = h.timeframe
    events, forming = scan(h, p) if len(h.days) > p["min_sessions"] else ([], None)
    record = _empty(s.symbol, price, stamp, source, tf)
    if price is None:
        reject("NO_PRICE", f"No price on {s.date}")

    chosen, found = None, []
    for ev in events:
        if ev.signal is None:
            continue
        r = _describe(s, h, ev, price, p)
        found.append((r, ev))
    passing = [(r, ev) for r, ev in found if not r["reasons"]]
    if passing:
        record |= min(passing, key=lambda x: (x[0]["distance_atr"], x[0]["signal_age"]))[0]
    elif found:
        record |= max(found, key=lambda x: (x[1].confirmed, x[1].e))[0]  # the latest, to say why it fails
    elif events:
        last = events[-1]
        record |= _range(h, last) | {"status": STATUS[last.status]}
        reject("NO_SIGNAL", f"{STATUS[last.status]} on {h.days[last.e].key}")
    elif forming:
        record |= _range(h, forming) | {"status": STATUS["consolidation"]}
        reject("NO_SIGNAL", f"In a consolidation of {record['consolidation_sessions']} {units(tf)}, nothing beyond it yet")
    else:
        enough = len(h.days) >= 5 * p["atr_period"] + p["min_sessions"]
        reject("NO_CONSOLIDATION" if enough else "INSUFFICIENT_HISTORY",
               "No consolidation with a fresh signal" if enough
               else f"Only {len(h.days)} completed {'days' if tf == '1d' else units(tf)}")
    recent = len(h.days) - (p["fresh_sessions"] + p["reclaim_sessions"] + 1)
    if any(i >= recent for i in h.gaps) or (h.days and h.sessions[h.days[-1].key] < h.today - (0 if h.final else 1)):
        record["data"] = "gap"
        reject("MISSING_DAY", f"A recent {NAMES[tf]} candle is missing")
    reasons += record.pop("reasons", [])
    record["passed"] = not reasons
    record["reasons"] = reasons
    record["value"] = record.get("distance_atr") if p["sort_by"] == "distance" else {
        "duration": record.get("consolidation_sessions"), "volume": record.get("confirmation_volume_ratio"),
        "dominance": None if record.get("dominance_score") is None else record["dominance_score"] * record.get("direction_sign", 0)}[p["sort_by"]]
    record["text"] = _text(record)
    return record


def _empty(symbol: str, price, stamp, source, timeframe: str = "1d") -> dict:
    return {"instrument": f"NSE:{symbol}", "symbol": symbol, "price": price, "price_time": stamp, "price_source": source,
            "timeframe": timeframe, "atr_timeframe": timeframe, "unit": units(timeframe), "signal_state": None,
            "consolidation_candles": None, "consolidation_start_time": None, "consolidation_end_time": None,
            "confirmation_time": None, "signal_age_candles": None,
            "signal_type": None, "signal": None, "direction": None, "direction_sign": 0, "status": STATUS["none"], "provisional": False,
            "confirmation_date": None, "signal_age": None, "event_date": None,
            "consolidation_start": None, "consolidation_end": None, "consolidation_sessions": None,
            "support": None, "resistance": None, "width_pct": None, "width_atr": None, "efficiency": None, "atr": None,
            "level": None, "distance_pct": None, "distance_atr": None, "proximity": None,
            "dominance_score": None, "dominance_class": None, "bullish_pressure_pct": None, "bearish_pressure_pct": None,
            "zones": None, "support_rejections": None, "resistance_rejections": None, "absorption": None,
            "alignment": None, "confirmation_volume_ratio": None, "penetration_atr": None, "close_penetration_atr": None, "sweep_extreme": None,
            "reclaim_date": None, "volume_timeframe": None, "volume_data_quality": None, "data": "ok"}


def _range(h: History, ev: Event) -> dict:
    days = h.days[ev.start:ev.e]
    closes = [d.close for d in days]
    width = ev.resistance - ev.support
    return {"consolidation_start": days[0].key, "consolidation_end": days[-1].key, "consolidation_sessions": len(days),
            "consolidation_candles": len(days), "consolidation_start_time": days[0].start, "consolidation_end_time": days[-1].end,
            "support": ev.support, "resistance": ev.resistance, "width_pct": width / ev.support * 100,
            "width_atr": width / ev.atr, "efficiency": efficiency(closes), "atr": ev.atr}


def _describe(s: Stock, h: History, ev: Event, price: float | None, p: dict) -> dict:
    """One signal with everything known about it now, and the reasons it doesn't pass."""
    reasons: list[dict] = []

    def reject(code: str, text: str) -> None:
        reasons.append({"code": code, "text": text})

    title, sign = TYPES[ev.signal]
    sweep = ev.signal.endswith("sweep")
    level = ev.resistance if ev.signal in ("breakout", "bearish_sweep") else ev.support
    conf = h.days[ev.confirmed]
    age = h.age(ev.confirmed)
    ratio = volume_ratio(h.days, ev.confirmed)
    out = _range(h, ev) | volume(h.days[ev.start:ev.e], ev.support, ev.resistance, p, h.timeframe, s) | {
        "signal_type": title, "signal": ev.signal, "direction": "Bullish" if sign == UP else "Bearish", "direction_sign": sign,
        "status": STATUS[ev.status], "provisional": conf.provisional or any(d.provisional for d in h.days[ev.e:]),
        "confirmation_date": conf.key, "signal_age": age, "event_date": h.days[ev.e].key, "level": level,
        "confirmation_time": conf.end, "signal_age_candles": age,
        "confirmation_volume_ratio": ratio,
        "penetration_atr": ev.penetration if sweep else None, "sweep_extreme": ev.extreme if sweep else None,
        # how far a breakout's own close went beyond the level, for display; a sweep's is penetration_atr
        "close_penetration_atr": None if sweep else (conf.close - level) * sign / ev.atr,
        "reclaim_date": conf.key if sweep else None}
    out["signal_state"] = "Provisional" if out["provisional"] else "Confirmed"
    out["alignment"] = alignment(sign, out["dominance_score"])
    if price is not None:
        # positive: on the side the signal expects; a breakout above, a sweep back inside
        distance = {"breakout": price - level, "breakdown": level - price, "bullish_sweep": price - level, "bearish_sweep": level - price}[ev.signal]
        out |= {"distance_atr": distance / ev.atr, "distance_pct": distance / level * 100,
                "proximity": proximity(distance / ev.atr) if distance >= 0 else None}

    if not p[ev.signal]:
        reject("TYPE_OFF", f"{title}s are switched off")
    if not ev.active:
        reject("INVALIDATED", f"Invalidated on {h.days[ev.ended].key}")
        out["status"] = STATUS["invalidated"]
    elif age >= p["fresh_sessions"]:
        reject("EXPIRED", f"Confirmed {age} {units(h.timeframe, age)} ago")
        out["status"] = STATUS["expired"]
    elif price is not None:
        d = out["distance_atr"]
        if sweep and not ev.support <= price <= ev.resistance:
            reject("OUTSIDE_RANGE", f"Price ₹{price:,.2f} is outside the range now")
        elif d < 0:
            reject("BACK_THROUGH_LEVEL", f"Price ₹{price:,.2f} is back {'below' if sign == UP else 'above'} the level")
        elif d > p["max_distance_atr"]:
            reject("EXTENDED", f"{d:.2f} ATR from the level")
            out["status"] = STATUS["extended"]
    if p["require_nr7"] and not _nr7(h, ev.e - 1):
        reject("NO_NR7", f"The last {units(h.timeframe, 1)} before the event was not an NR7")
    if p["require_volume"] and ev.signal in ("breakout", "breakdown") and (ratio is None or ratio < p["volume_ratio"]):
        reject("LOW_VOLUME", "Breakout volume not known" if ratio is None else f"Breakout volume {ratio:.2f}x the average")
    score = out["dominance_score"]
    if p["min_dominance"] != "any" or p["alignment"] != "any":
        if score is None:
            reject("NO_DOMINANCE", "Volume dominance not known")
        else:
            least = {"any": 0, "moderate": NEUTRAL, "strong": STRONG}[p["min_dominance"]]
            if abs(score) <= least:
                reject("WEAK_DOMINANCE", f"Volume dominance {score:+.1f}")
            if p["alignment"] == "aligned" and out["alignment"] != "Aligned" or \
                    p["alignment"] == "not_conflicting" and out["alignment"] == "Conflicting":
                reject("ALIGNMENT", f"Volume {out['alignment'].lower()} with the signal")
    out["reasons"] = reasons
    return out


def _nr7(h: History, i: int) -> bool:
    """The candle's range is narrower than each of the six before it."""
    if i < 6:
        return False
    ranges = [round(d.high - d.low, 6) for d in h.days[i - 6:i + 1]]
    return ranges[-1] < min(ranges[:-1])


def _text(r: dict) -> str:
    if r["reasons"] and r["signal"] is None:
        return "; ".join(x["text"] for x in r["reasons"])
    if r["signal"] is None:
        return r["status"]
    one, many = units(r["timeframe"], 1), units(r["timeframe"])
    now = "today" if r["timeframe"] == "1d" else f"this {one}"
    when = {0: now, 1: f"the {one} before"}.get(r["signal_age"], f"{r['signal_age']} {many} ago")
    where = "" if r["distance_atr"] is None else f", {r['distance_atr']:.2f} ATR from ₹{r['level']:,.2f}"
    head = f"{r['signal_type']} {when}{where}{' (provisional)' if r['provisional'] else ''}"
    return f"{head}: {'; '.join(x['text'] for x in r['reasons'])}" if r["reasons"] else head

