"""Liquidity: is enough of a stock traded to get in and out without moving its price?

Usually the first scanner of a pipeline. It says nothing about direction, and there is no combined
score: every limit works on its own, and an empty one is off. Unlike the other kinds it returns a
whole record per stock, so that a rejection always comes with its reasons.

Kite has no history of the value really traded, so it is estimated: close x volume of each day.
Days are the exchange's own: those on which the index traded a normal session.
"""

from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, time, timedelta

from ..clock import IST, to_ist
from .kinds import CRORE, WHOLE, WHOLE_DAY, Market, Param, Stock, kind

CLOSE = time(15, 30)
STALE = timedelta(seconds=60)  # older than this, a quote no longer tells the spread
# Opening this far from the last close looks like a split or bonus that only one side of the history has.
BREAK = (0.7, 1.4)

RANKS = {"avg_traded_value": "Average traded value", "avg_volume": "Average volume", "price": "Price", "spread_bps": "Bid-ask spread"}


# -------------------------------------------------------------------- history
def sessions(index: dict, as_of: datetime) -> list[str]:
    """Trading days that were over at ``as_of``, without short special sessions."""
    today = as_of.date().isoformat()
    return [d for d, c in index.items() if len(c) >= WHOLE and (d < today or (d == today and as_of.time() >= CLOSE))]


def daily_bar(candles: dict[int, tuple], expected: dict[int, tuple]) -> tuple[float, float, float] | None:
    """(open, close, volume) of one day; None if a candle is missing or a number is impossible.
    The last candle may be missing: from August 2026 Kite had none for the closing auction."""
    if any(q not in candles for q in expected if q < WHOLE_DAY):
        return None
    if any(not math.isfinite(x) for c in candles.values() for x in c) or any(min(c[:4]) <= 0 or c[4] < 0 for c in candles.values()):
        return None
    volume = sum(c[4] for c in candles.values())
    return (candles[0][0], candles[max(candles)][3], volume) if volume > 0 else None


def averages(bars: list[tuple[float, float, float]]) -> tuple[float, float]:
    """(traded value in rupees, shares) of an average day."""
    return sum(c * v for _, c, v in bars) / len(bars), sum(v for _, _, v in bars) / len(bars)


# ---------------------------------------------------------------------- quote
def spread_bps(bid: float, ask: float) -> float:
    return (ask - bid) / ((bid + ask) / 2) * 10_000


def read_quote(quote: dict | None, at: datetime) -> tuple[str, float | None, float | None]:
    """(status, bid, ask); without a usable quote there are no prices."""
    if not quote:
        return "missing", None, None
    try:
        bid, ask = (float(quote["depth"][side][0]["price"]) for side in ("buy", "sell"))
        stamp = to_ist(quote["timestamp"])
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return "invalid", None, None
    if not (math.isfinite(bid) and math.isfinite(ask) and 0 < bid < ask):
        return "invalid", None, None
    return ("stale", None, None) if abs(at - stamp) > STALE else ("ok", bid, ask)


NO_QUOTE = {"missing": "No quote from Kite", "invalid": "No valid bid and ask", "stale": "The quote is older than a minute",
            "historical": "Past quotes are not available", "not_requested": "Not available"}


# --------------------------------------------------------------------- scanner
def _rule(p: dict) -> str:
    parts = []
    if p["min_avg_daily_traded_value_crore"] is not None:
        parts.append(f"at least ₹{p['min_avg_daily_traded_value_crore']:,g} crore a day")
    if p["min_avg_daily_volume"] is not None:
        parts.append(f"at least {p['min_avg_daily_volume']:,} shares a day")
    if p["min_price"] is not None:
        parts.append(f"price at least ₹{p['min_price']:,g}")
    if p["fno_only"]:
        parts.append("with futures and options")
    if p["max_bid_ask_spread_bps"] is not None:
        parts.append(f"spread at most {p['max_bid_ask_spread_bps']:g} bps")
    order = "highest" if p["rank_order"] == "descending" else "lowest"
    return f"Liquidity over {p['lookback_days']} days: {', '.join(parts) or 'no limit'}. {RANKS[p['rank_by']]}, {order} first"


def _needs_quotes(p: dict) -> bool:
    return p["max_bid_ask_spread_bps"] is not None or p["rank_by"] == "spread_bps"


def _order(records: dict[str, dict], p: dict) -> list[str]:
    """The stocks in the chosen order; those without the value come last either way."""
    sign = -1 if p["rank_order"] == "descending" else 1
    return sorted(records, key=lambda s: ((x := records[s]["value"]) is None, sign * (x or 0), s))


def _warnings(records: dict[str, dict], p: dict, market: Market) -> list[str]:
    out = []
    if market.historical:
        day = market.as_of.date().isoformat()
        if p["fno_only"]:
            out.append(f"Which stocks had futures and options on {day} is not known, so none can pass “Only F&O stocks”. Switch that filter off to look at a past day.")
        if market.todays_list:
            out.append(f"The stocks to start with are today's F&O stocks, not those of {day}. Stocks that have left the list since are missing.")
        if _needs_quotes(p):
            out.append("Bid and ask of a past day are not available.")
    elif _needs_quotes(p) and (bad := Counter(r["data"]["quote"] for r in records.values() if r["data"]["quote"] != "ok")):
        out.append(f"No usable quote for {sum(bad.values())} of {len(records)} stocks ({', '.join(f'{k}: {n}' for k, n in bad.most_common())}). "
                   "Quotes are live only while the market is open.")
    for status, words in (("insufficient", f"Fewer than {p['lookback_days']} complete days"), ("price_break", "A price jump that looks like a split or bonus")):
        if names := [r["symbol"] for r in records.values() if r["data"]["history"] == status]:
            out.append(f"{words}: {', '.join(names)}.")
    if names := [r["symbol"] for r in records.values() if r["data"]["price"] != "ok"]:
        out.append(f"No price on the day of the scan: {', '.join(names)}.")
    return out


@kind("liquidity", "Liquidity",
      "Keeps stocks that trade enough. An empty limit is off. Averages use completed days only, never today's unfinished one. "
      "Traded value is estimated as close × volume. Use it first in a pipeline, and “Keep the top” after it to take the first ones in its order.", "",
      (Param("min_avg_daily_traded_value_crore", "Lowest traded value (₹ crore a day)", 50, 0, optional=True),
       Param("min_avg_daily_volume", "Lowest volume (shares a day)", 100_000, 0, whole=True, optional=True),
       Param("min_price", "Lowest price (₹)", 100, 0, optional=True),
       Param("max_bid_ask_spread_bps", "Widest bid-ask spread (bps)", None, 0, optional=True),
       Param("fno_only", "Only F&O stocks", True, flag=True),
       Param("lookback_days", "Days to average", 20, 2, 250, whole=True),
       Param("rank_by", "Rank by", "avg_traded_value", choices=tuple(RANKS.items())),
       Param("rank_order", "Order", "descending", choices=(("descending", "Highest first"), ("ascending", "Lowest first")))),
      _rule, lambda record, p: record["passed"], records=True, order=_order, quotes=_needs_quotes, warnings=_warnings)
def liquidity(s: Stock, p: dict) -> dict:
    market = s.market or Market(datetime.fromisoformat(s.date).replace(hour=9, minute=15, tzinfo=IST) + timedelta(minutes=15 * s.upto))
    reasons: list[dict] = []

    def reject(code: str, text: str) -> None:
        reasons.append({"code": code, "text": text})

    price = s.price if s.today else None
    if price is not None and not (math.isfinite(price) and price > 0):
        price = None
    if price is None:
        reject("NO_PRICE", f"No price on {s.date}")
    elif p["min_price"] is not None and price < p["min_price"]:
        reject("PRICE_BELOW_MIN", f"Price ₹{price:,.2f} is below ₹{p['min_price']:,g}")

    n = p["lookback_days"]
    window = sessions(s.index, market.as_of)[-n:]
    bars = [(d, b) for d in window if (b := daily_bar(s.days.get(d, {}), s.index[d]))]
    history, value, volume = "insufficient", None, None
    if len(bars) == n:
        opens = [b[0] for _, b in bars[1:]]
        if s.date > window[-1] and 0 in s.today:
            opens.append(s.today[0][0])
        if any(not BREAK[0] < o / b[1] < BREAK[1] for o, (_, b) in zip(opens, bars)):
            history = "price_break"
        else:
            history = "ok"
            value, volume = averages([b for _, b in bars])
    if value is None:
        # only a filter or ranking that needs the averages makes the missing history a reason
        if p["min_avg_daily_traded_value_crore"] is not None or p["min_avg_daily_volume"] is not None or p["rank_by"].startswith("avg_"):
            if history == "price_break":
                reject("PRICE_BREAK", "A price jump looks like a split or bonus the history does not fully reflect")
            else:
                reject("INSUFFICIENT_HISTORY", f"Only {len(bars)} of {n} days are complete")
    else:
        if p["min_avg_daily_traded_value_crore"] is not None and value < p["min_avg_daily_traded_value_crore"] * CRORE:
            reject("TRADED_VALUE_BELOW_MIN", f"Traded value ₹{value / CRORE:,.2f} cr a day is below ₹{p['min_avg_daily_traded_value_crore']:,g} cr")
        if p["min_avg_daily_volume"] is not None and volume < p["min_avg_daily_volume"]:
            reject("VOLUME_BELOW_MIN", f"{volume:,.0f} shares a day are fewer than {p['min_avg_daily_volume']:,}")

    fno = None if market.historical or market.fno is None else s.symbol in market.fno
    if p["fno_only"] and fno is None:
        reject("FNO_UNKNOWN", f"Not known if it had futures and options on {s.date}")
    elif p["fno_only"] and not fno:
        reject("NOT_FNO", "No futures and options")

    if market.historical:
        quote, bid, ask = "historical", None, None
    elif market.quotes is None:
        quote, bid, ask = "not_requested", None, None
    else:
        quote, bid, ask = read_quote(market.quotes.get(s.symbol), market.quoted_at or market.as_of)
    spread = spread_bps(bid, ask) if quote == "ok" else None
    if p["max_bid_ask_spread_bps"] is not None:
        if spread is None:
            reject(f"QUOTE_{quote.upper()}", NO_QUOTE[quote])
        elif spread > p["max_bid_ask_spread_bps"]:
            reject("SPREAD_ABOVE_MAX", f"Spread {spread:.1f} bps is above {p['max_bid_ask_spread_bps']:g}")

    found = {"avg_traded_value": value, "avg_volume": volume, "price": price, "spread_bps": spread}
    return {
        "instrument": f"NSE:{s.symbol}", "instrument_token": market.tokens.get(s.symbol), "symbol": s.symbol,
        "timestamp": market.as_of.isoformat(timespec="seconds"), **found,
        "avg_traded_value_crore": None if value is None else value / CRORE,
        "traded_value_source": None if value is None else "estimated",
        "fno": fno, "bid": bid, "ask": ask, "observations": len(bars), "lookback_days": n,
        "passed": not reasons, "reasons": reasons,
        "data": {"price": "missing" if price is None else "ok", "history": history,
                 "fno": "historical" if market.historical else "unknown" if fno is None else "ok", "quote": quote},
        "value": found[p["rank_by"]], "text": _text(p["rank_by"], found, reasons)}


def _text(by: str, found: dict, reasons: list[dict]) -> str:
    if reasons:
        return "; ".join(r["text"] for r in reasons)
    x = found[by]
    if x is None:
        return "Passed"
    return {"avg_traded_value": lambda: f"₹{x / CRORE:,.0f} cr", "avg_volume": lambda: f"{x:,.0f}",
            "price": lambda: f"₹{x:,.2f}", "spread_bps": lambda: f"{x:.1f} bps"}[by]()
