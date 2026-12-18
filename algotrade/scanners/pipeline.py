"""Runs scanners one after the other: each sees only the stocks that passed all before it."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time

from .. import opportunity as op
from ..clock import IST, Clock
from ..opportunity_scan import SERIES, STUDIED, Download, Job, KitePrices, ScanError, each_stock, retry, symbols_from
from . import kinds
from .store import ScannerStore, plan

log = logging.getLogger("algotrade.scanners")


@dataclass(frozen=True)
class Step:
    id: str
    name: str
    kind: kinds.Kind
    params: dict

    @classmethod
    def of(cls, saved: dict) -> Step:
        k = kinds.get(saved["kind"])
        return cls(saved["id"], saved["name"], k, k.clean(saved["params"]))

    @property
    def rule(self) -> str:
        return self.kind.rule(self.params)

    @property
    def by_place(self) -> bool:
        return self.kind.id == "top" and self.params["by"] == "liquidity"

    def passes(self, x) -> bool:
        return self.kind.passes is None or self.kind.passes(x, self.params)

    def text(self, x) -> str:
        return kinds.text(self.kind, x, self.params)


def moment(index: dict, day: date | None, at: time | None = None) -> tuple[str, int]:
    """The day to look at, and how many of its candles have ended. Without ``day`` the last one; with
    ``at`` only the candles that had ended by then."""
    for d in sorted(index, reverse=True):
        if day is None or d == day.isoformat():
            upto = 0
            while upto in index[d]:
                upto += 1
            if at is not None:
                upto = min(upto, max(0, (at.hour * 60 + at.minute - 555) // 15))
                if not upto:
                    raise ScanError(f"No 15-minute candle had ended by {at:%H:%M} on {d}: choose 09:30 or later")
            if upto:
                return d, upto
    raise ScanError(f"No prices{f' on {day}' if day else ''}: a holiday, or before 09:30")


def check_order(steps: list[Step]) -> None:
    for n, step in enumerate(steps):
        if step.by_place and not any(s.kind.order for s in steps[:n]):
            raise ValueError(f"{step.name} keeps the first stocks in the order of a liquidity scanner: put one before it")


def market(download: Download, steps: list[Step], day: date | None, at: datetime | None = None) -> kinds.Market:
    """A past day is looked at as it was at its end, or at ``at``, and without what is only known for
    today, as is today at an earlier time."""
    historical = (day is not None and day < download.today) or at is not None
    quotes = quoted_at = None
    if not historical and any(s.kind.quotes(s.params) for s in steps):
        try:
            quotes = {k.removeprefix("NSE:"): q for k, q in download.quotes().items()}
        except Exception as exc:
            if type(exc).__name__ == "TokenException":
                raise
            log.warning("no quotes: %s", type(exc).__name__)
            quotes = {}  # every stock is then reported as one without a quote
        quoted_at = download.clock.now()
    return kinds.Market(
        as_of=at or (datetime.combine(day, time(15, 30), IST) if historical else download.now), historical=historical,
        fno=frozenset(s.removeprefix("NSE:") for s in download.derivatives), todays_list=download.symbols is download.derivatives,
        tokens={s.removeprefix("NSE:"): download.listed[s].token for s in download.symbols}, quotes=quotes, quoted_at=quoted_at)


def measure(stock: kinds.Stock, steps: list[Step]) -> dict[str, float | dict | None]:
    """The values of one stock until the first filter it fails. A ranking can't be judged from
    one stock, so the stock goes on and ``sift`` decides."""
    out = {}
    for step in steps:
        x = out[step.id] = step.kind.measure(stock, step.params) if stock.today or step.kind.records else None
        if x is None or not step.passes(x):
            break
    return out


def sift(values: dict[str, dict], steps: list[Step], market: kinds.Market | None = None) -> tuple[list[str], list[dict]]:
    """``values``: stock -> scanner -> number or record. The stocks left at the end, and what every step did."""
    left, report = sorted(values), []
    for step in steps:
        known = [s for s in left if values[s].get(step.id) is not None]
        kept = [s for s in known if step.passes(values[s][step.id])]
        if step.kind.order:
            kept = step.kind.order({s: values[s][step.id] for s in kept}, step.params)
        if step.by_place:
            for place, s in enumerate(known, 1):
                values[s][step.id] = place
            kept = known[:step.params["count"]]
        elif step.kind.passes is None:
            kept = sorted(kept, key=lambda s: (-values[s][step.id], s))[:step.params["count"]]
        report.append({
            "id": step.id, "name": step.name, "kind": step.kind.id, "rule": step.rule, "in": len(left), "out": len(kept),
            "dropped": [{"symbol": s, "text": step.text(values[s][step.id])} for s in sorted(set(known) - set(kept))],
            "unknown": sorted(set(left) - set(known))})
        if step.kind.records:
            records = {s: values[s][step.id] for s in [*kept, *sorted(set(left) - set(kept))]}
            report[-1] |= {"records": list(records.values()),
                           "warnings": step.kind.warnings(records, step.params, market) if step.kind.warnings and market else []}
        left = kept
    return left, report


def timeframes(steps: list[Step]) -> list[str]:
    """The candle timeframes the scanners read that are fetched at their own interval: all but 15 minutes,
    which every run has."""
    used = {tf for s in steps for tf in s.kind.timeframes(s.params)}
    return [tf for tf in SERIES if tf in used]


def run(download: Download, steps: list[Step], day: date | None = None, progress=lambda done, total: None,
        at: time | None = None) -> dict:
    """With ``at`` the day is looked at as it was at that time: only candles that had ended by then, of
    every timeframe, and nothing that is only known live (quotes, the candle still forming)."""
    progress(0, len(download.symbols) + 1)
    index = download.days(op.INDEX)
    found, upto = moment(index, day, at)
    when = None
    if at is not None:  # never later than the download: a later candle would be only partly there
        when = min(datetime.combine(date.fromisoformat(found), at, IST), download.now)
    now = market(download, steps, day, when)
    values, prices = {}, {}
    # every timeframe once per stock, shared by all scanners; NIFTY's are the calendar
    fetched = timeframes(steps)
    forming = not now.historical and any(s.params.get("provisional") for s in steps)
    calendars = {tf: retry(lambda tf=tf: download.series(op.INDEX, tf, forming)) for tf in fetched}

    def more(symbol: str) -> dict:
        return {tf: (download.series(symbol, tf, forming), calendars[tf]) for tf in fetched}

    def one(name: str, days: dict, native: dict | None = None) -> None:
        stock = kinds.Stock(name, days, index, found, upto, market=now, native=native or {})
        values[name] = measure(stock, steps)
        prices[name] = stock.price if stock.today else None

    failed = each_stock(download, one, progress, more if fetched else None)
    left, report = sift(values, steps, now)
    end = 555 + 15 * upto
    return {
        "date": found, "until": f"{when:%H:%M}" if when else f"{end // 60:02d}:{end % 60:02d}", "stocks": len(download.symbols), "failed": failed, "steps": report,
        "passed": [{"symbol": s, "price": prices[s],
                    "values": {x.id: {"value": v["value"] if isinstance(v := values[s][x.id], dict) else v, "text": x.text(v)} for x in steps}} for s in left]}


class PipelineJob(Job):
    """Saved scanners, and one run of a pipeline at a time in a thread of its own."""

    name = "scanner-pipeline"

    def __init__(self, prices: KitePrices, clock: Clock, store: ScannerStore, watchlist):
        super().__init__(clock)
        self.prices, self.store, self.watchlist = prices, store, watchlist

    def state(self) -> dict:
        saved = self.store.all()
        return {**self._state, "kinds": kinds.describe(), "scanners": [self._with_rule(s) for s in saved["scanners"]],
                "pipelines": saved["pipelines"], "lists": {
                    "watchlist": [s.removeprefix("NSE:") for s in self.watchlist() if s != op.INDEX], "studied": list(STUDIED)}}

    @staticmethod
    def _with_rule(saved: dict) -> dict:
        try:
            return {**saved, "rule": Step.of(saved).rule, "problem": None}
        except ValueError as exc:  # its kind or a setting no longer exists in the code
            return {**saved, "rule": "", "problem": str(exc)}

    def resolve(self, body: dict) -> tuple[str | None, dict, list[Step]]:
        """Name, plan and scanners of ``{"id"}`` (a saved pipeline) or of a selection that isn't saved."""
        saved, name = self.store.all(), None
        if body.get("id"):
            body = next((p for p in saved["pipelines"] if p["id"] == body["id"]), None)
            if body is None:
                raise ValueError("no such pipeline")
            name = body["name"]
        chosen, by_id = plan(body), {s["id"]: s for s in saved["scanners"]}
        if missing := [s for s in chosen["steps"] if s not in by_id]:
            raise ValueError(f"no scanner {', '.join(missing)}")
        steps = [Step.of(by_id[s]) for s in chosen["steps"]]
        check_order(steps)
        return name, chosen, steps

    def symbols(self, chosen: dict) -> list[str] | None:
        """None: every stock with futures and options."""
        if chosen["universe"] == "fno":
            return None
        return symbols_from({"own": chosen["symbols"], "studied": STUDIED, "watchlist": self.watchlist()}[chosen["universe"]])

    def at(self, body: dict, day: date | None) -> time | None:
        """The time of day to look at, ``{"time": "HH:MM"}``; None: the end of the day, or now."""
        if not body.get("time"):
            return None
        try:
            at = time.fromisoformat(body["time"])
        except (TypeError, ValueError):
            raise ValueError("time must be HH:MM") from None
        if not time(9, 15) <= at <= time(15, 30) or at.second or at.microsecond:
            raise ValueError("time must be a minute between 09:15 and 15:30")
        now = self.clock.now()
        if (day or now.date()) == now.date() and at > now.time():
            raise ValueError("time must not be in the future")
        return at

    def start(self, body: dict) -> dict:
        name, chosen, steps = self.resolve(body)
        symbols, day = self.symbols(chosen), self.day(body)
        at = self.at(body, day)
        self.begin(lambda: {"name": name, "universe": chosen["universe"],
                            **run(self.prices.open(symbols, day), steps, day, self._progress, at)})
        return self.state()


def text(r: dict) -> str:
    out = [f"{r.get('name') or 'Pipeline'}: {r['stocks']} stocks, prices until {r['until']} on {r['date']}", ""]
    out += [f"{n}. {s['name']:<32}{s['in']:>5} ->{s['out']:>5}   {s['rule']}" for n, s in enumerate(r["steps"], 1)]
    if r["passed"]:
        out += ["", f"{'Stock':<14}{'Price':>12}" + "".join(f"{s['name'][:17]:>19}" for s in r["steps"])]
        out += [f"{p['symbol']:<14}{p['price']:>12,.2f}" + "".join(f"{p['values'][s['id']]['text']:>19}" for s in r["steps"])
                for p in r["passed"]]
    else:
        out += ["", "No stock passed every scanner."]
    for s in r["steps"]:
        if rejected := [x for x in s.get("records", ()) if not x["passed"]]:
            counts = Counter(y["code"] for x in rejected for y in x["reasons"])
            out += ["", f"{s['name']}: {len(rejected)} rejected ({', '.join(f'{c} {n}' for c, n in counts.most_common())})"]
            out += [f"  {x['symbol']:<14}{x['text']}" for x in rejected]
        out += [f"Warning: {w}" for w in s.get("warnings", ())]
    if r["failed"]:
        out += ["", f"No prices from Kite: {', '.join(r['failed'])}"]
    return "\n".join([*out, "", "A list of stocks that match, not a trade signal."])
