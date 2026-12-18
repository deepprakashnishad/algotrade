"""The lifecycle shared by the strategies that trade signals of the Consolidation Opportunity Scanner
(CBC, CLSR). Research and replay only. Each strategy gives its settings, the scanner signals it
trades and its rules on execution candles; everything else is here, once.

Two timeframes, both from the deployment's settings: the scanner's candles (role SCANNER) find and
judge the signal, the execution candles (role EXECUTION) carry the price action, the entry, the stop
and the exits. When the scanner estimates volume from candles that are neither, they are loaded too
(role VOLUME), only for the scanner. Roles of the same length share one set of candles.

On every completed scanner candle the scanner is asked, as of that moment, about this stock. A signal
confirmed by that very candle becomes an opportunity, if the scanner passes it (it may be extended).
From then on each completed execution candle advances the strategy's rules (``advance``); the
scanner, asked again on its next candles, can still invalidate or expire it. An entry decided on a
candle's close is filled by the replay at the next tradable open.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from ...clock import IST
from ...indicators import WilderDMI
from ...market_sessions import NO_GATE
from ...marketdata.candles import SESSION_CLOSE, candle_end
from ...models import Candle, Direction, Instrument
from ...scanners.bars import TIMEFRAMES
from ...strategy.base import Strategy, StrategyContext
from ...strategy.stops import PriceRef, StructureStop, Target
from ...timeframes import DAY_MIN, Timeframe, TradingProfile
from .config import ConfigError, check_pair, effective_scanner, volume_timeframe
from .scanner import evaluate, signal_id
from .setup import (COMPLETED, ENTERED, ENTRY_READY, EXTENDED, INVALIDATED, NOT_ELIGIBLE, REJECTED, SUPERSEDED,
                    TRADED, Bar, Decision, Moment, ScannerSignal, Setup)

log = logging.getLogger("algotrade.strategy.consolidation")


@dataclass
class _Stock:
    inst: Instrument
    dmi: WilderDMI
    candles: int = 0
    atr: float | None = None
    opp: Setup | None = None
    seen: set[str] = field(default_factory=set)       # scanner signals already looked at: one opportunity each
    finished: list[Setup] = field(default_factory=list)


class ScannerSignalStrategy(Strategy):
    """Subclasses set the class attributes and implement ``new_setup``, ``advance`` and ``baseline``."""

    roles = ("SCANNER", "EXECUTION")
    short_name = ""                       # CBC, CLSR: in messages
    params_class: type                    # ``parse(dict)`` -> settings with scanner, execution, entry, risk
    traded: tuple[str, ...] = ()          # the scanner's signal types the strategy trades
    none_traded = ""                      # the message when the scanner gives none of them
    price_only = frozenset({"EXTENDED", "BACK_THROUGH_LEVEL"})  # scanner reasons about the price now, not the signal
    waiting: tuple[str, ...] = ()         # the states before the entry
    research_module = ""                  # module with VARIANTS and report(), relative to the subclass's package

    # ---- configuration ---------------------------------------------------------------
    @classmethod
    def resolve(cls, params: dict):
        """The settings, and the one effective scanner configuration."""
        p = cls.params_class.parse(params)
        scanner = effective_scanner(p.scanner, cls.traded, cls.none_traded)
        return p.with_scanner(scanner), scanner

    @classmethod
    def choose_timeframes(cls, profile: TradingProfile, params: dict, timeframe: str | None) -> dict[str, Timeframe]:
        if timeframe is not None:
            raise ConfigError(f"{cls.short_name} takes its candles from scanner.timeframe and execution.timeframe; "
                              "don't set timeframe")
        p, scanner = cls.resolve(params)
        own, execution = scanner["params"]["timeframe"], p.execution.timeframe
        check_pair(own, execution, profile.overnight)
        out = {"SCANNER": Timeframe(own), "EXECUTION": Timeframe(execution)}
        shorter = volume_timeframe(scanner["params"])
        if shorter is not None and shorter not in (own, execution):
            out["VOLUME"] = Timeframe(shorter)
        return out

    @classmethod
    def execution_history(cls, p) -> int:
        """Execution candles needed before the first trading day: the ATR's warm-up, five lengths."""
        return 5 * p.execution.atr_period + p.entry.lookback + 2

    @classmethod
    def history_candles(cls, params: dict) -> dict[str, int]:
        """The scanner looks back over its longest range and the signals that can still be fresh, after
        five ATR lengths of warm-up (as the scanner does)."""
        p, scanner = cls.resolve(params)
        sp = scanner["params"]
        span = sp["max_sessions"] + sp["fresh_sessions"] + sp["reclaim_sessions"] + 5
        out = {"SCANNER": 5 * sp["atr_period"] + 2 * span, "EXECUTION": cls.execution_history(p)}
        shorter = volume_timeframe(sp)
        if shorter is not None:
            own = TIMEFRAMES[sp["timeframe"]]
            per = (375 if own >= DAY_MIN else own) // TIMEFRAMES[shorter] + 1
            if shorter == p.execution.timeframe:
                out["EXECUTION"] = max(out["EXECUTION"], span * per)
            else:
                out["VOLUME"] = span * per
        return out

    @classmethod
    def longest_replay_bar(cls, profile: TradingProfile) -> int | None:
        """Within a day, 1-minute bars order the entry, stop and target finer than execution candles.
        Over days the execution candle is fine enough."""
        return None if profile.overnight else 1

    @classmethod
    def _research(cls):
        import importlib

        return importlib.import_module(cls.research_module, cls.__module__.rsplit(".", 1)[0])

    @classmethod
    def research_variants(cls, sessions: list[str]) -> dict[str, dict]:
        return cls._research().VARIANTS

    @classmethod
    def research_report(cls, runs: dict, folders: dict, market: dict, out) -> str:
        return cls._research().report(runs, folders, market, out)

    def __init__(self, name, tokens, params=None, windows=None):
        self.p, self.scanner = self.resolve(params or {})
        super().__init__(name, tokens, params, windows)
        self.roles_at: dict[int, set[str]] = defaultdict(set)
        for role, tf in self.role_timeframes.items():
            self.roles_at[tf.minutes].add(role)
        shorter = volume_timeframe(self.scanner["params"])
        self.volume_role = None if shorter is None else "EXECUTION" if shorter == self.p.execution.timeframe else "VOLUME"
        self.stocks: dict[int, _Stock] = {}
        self._due: dict[int, set[str]] = defaultdict(set)
        self.journal, self.gate = None, NO_GATE
        self.config = {"strategy": self.p.snapshot(), "scanner": self.scanner, "version": self.version,
                       "profile": self.profile.name, "timeframes": {r: str(t) for r, t in self.role_timeframes.items()}}

    def configure_runtime(self, runtime: dict) -> None:
        if runtime.get("run_mode") != "replay":
            raise ValueError(f"{self.name}: {self.version} is for historical research and replays only; it does not "
                             "paper trade or trade live. Set replay_only = true on its [[strategies]] entry.")
        self.journal = runtime.get("journal")
        self.gate = runtime.get("entry_gate") or NO_GATE

    def on_start(self, ctx: StrategyContext) -> None:
        for token in self.tokens:
            st = self.stocks[token] = _Stock(ctx.instrument(token), WilderDMI(self.p.execution.atr_period))
            for c in ctx.candles(token, "EXECUTION"):
                self._atr(st, c)

    def _atr(self, st: _Stock, c: Candle) -> None:
        """Wilder's ATR of the execution candles, used once five lengths of them are known."""
        atr = st.dmi.update(c.high, c.low, c.close)[3]
        st.candles += 1
        st.atr = atr if st.candles >= 5 * self.p.execution.atr_period else None

    # ---- what each strategy decides --------------------------------------------------
    def new_setup(self, ctx: StrategyContext, st: _Stock, signal: ScannerSignal, now: datetime) -> Setup:
        raise NotImplementedError

    def refuse(self, o: Setup) -> str:
        """A reason of the strategy's own not to take the signal at all, or ""."""
        return ""

    def advance(self, o: Setup, bar: Bar, now: Moment) -> Decision | None:
        raise NotImplementedError

    def baseline(self, o: Setup, price: float, at: datetime, now: Moment) -> Decision | None:
        raise NotImplementedError

    def entry_reason(self, o: Setup) -> str:
        return f"{self.short_name} {o.signal.signal} ({self.p.entry.model})"

    def entry_facts(self, o: Setup) -> dict:
        return {}

    # ---- events ----------------------------------------------------------------------
    def on_candle(self, ctx: StrategyContext, candle: Candle) -> None:
        st, roles = self.stocks.get(candle.token), self.roles_at.get(candle.timeframe)
        if st is None or not roles:
            return
        if "EXECUTION" in roles:
            self._atr(st, candle)
        self._due[candle.token] |= roles

    def on_batch_end(self, ctx: StrategyContext) -> None:
        """Every candle that completed at this moment is known: the scanner first, so that an
        invalidation it sees counts before an entry on the same moment."""
        due, self._due = dict(self._due), defaultdict(set)
        now = ctx.now()
        for token in sorted(due):
            st = self.stocks[token]
            if "SCANNER" in due[token]:
                self._scan(ctx, st, now)
            if "EXECUTION" in due[token]:
                self._step(ctx, st, ctx.candles(token, "EXECUTION")[-1], now)

    def on_data_gap(self, ctx: StrategyContext, token: int, timeframe: int, missing: list) -> None:
        st = self.stocks.get(token)
        if st and st.opp and st.opp.state in self.waiting:
            self._finish(st, st.opp, ctx.now(), INVALIDATED, INVALIDATED, "CANDLES_MISSING")

    def on_position_closed(self, ctx: StrategyContext, token: int, net_pnl: float, reason: str, record=None) -> None:
        st = self.stocks.get(token)
        o = st.opp if st else None
        if o is None or o.state not in (ENTRY_READY, ENTERED):
            return
        if record is None:
            return self._finish(st, o, ctx.now(), INVALIDATED, REJECTED, "ENTRY_NOT_FILLED")
        o.trade = {"entry": record.entry_price, "exit": record.exit_price, "exit_reason": record.exit_reason,
                   "net_pnl": record.net_pnl, "entry_time": record.entry_time.isoformat(),
                   "exit_time": record.exit_time.isoformat()}
        if o.state == ENTRY_READY:
            o.move(record.entry_time, ENTERED, "FILLED", entry=record.entry_price)
        self._finish(st, o, ctx.now(), COMPLETED, TRADED, record.exit_reason)

    # ---- the scanner ------------------------------------------------------------------
    def _scan(self, ctx: StrategyContext, st: _Stock, now: datetime) -> None:
        token, sp = st.inst.token, self.scanner["params"]
        executions = ctx.candles(token, "EXECUTION")
        if not executions:
            return
        price = executions[-1].close
        volume = None if self.volume_role is None else (volume_timeframe(sp), ctx.candles(token, self.volume_role))
        h, found = evaluate(st.inst.tradingsymbol, sp["timeframe"], ctx.candles(token, "SCANNER"), sp, price, now,
                            self.traded, volume)
        ids = {signal_id(st.inst.tradingsymbol, sp["timeframe"], h, ev): (r, ev) for r, ev in found}
        o = st.opp
        if o is not None and o.state in self.waiting:  # what the scanner says of it now
            known = ids.get(o.signal.id)
            codes = {x["code"] for x in known[0]["reasons"]} if known else set()
            if known is None:
                self._finish(st, o, now, INVALIDATED, INVALIDATED, "SCANNER_SIGNAL_LOST")
            elif "INVALIDATED" in codes:
                self._finish(st, o, now, INVALIDATED, INVALIDATED, "SCANNER_INVALIDATED")
            elif "EXPIRED" in codes:
                self._finish(st, o, now, "EXPIRED", "EXPIRED", "SIGNAL_EXPIRED")
        last = len(h.days) - 1
        for sid, (r, ev) in ids.items():
            if ev.confirmed != last or sid in st.seen:
                continue  # only a signal that the candle just completed has confirmed
            st.seen.add(sid)
            codes = {x["code"] for x in r["reasons"]}
            if "TYPE_OFF" not in codes:
                self._activate(ctx, st, h, ev, r, sid, codes, now, executions[-1])

    def _activate(self, ctx, st: _Stock, h, ev, r: dict, sid: str, codes: set[str], now: datetime, last: Candle) -> None:
        sp, conf = self.scanner["params"], h.days[ev.confirmed]
        signal = ScannerSignal(
            sid, st.inst.tradingsymbol, r["direction_sign"], ev.signal, r["level"], ev.support, ev.resistance, ev.atr,
            sp["timeframe"], datetime.fromisoformat(conf.start), datetime.fromisoformat(conf.end), now,
            sp["fresh_sessions"], sp["max_distance_atr"],
            record={**r, "first_breach_start": h.days[ev.e].start, "first_breach_end": h.days[ev.e].end,
                    "event_candles": ev.confirmed - ev.e + 1})
        o = self.new_setup(ctx, st, signal, now)
        o.transitions.append({"at": now.isoformat(), "from": None, "to": o.state, "reason": "SCANNER_SIGNAL",
                              "scanner_reasons": sorted(codes)})
        why = ("SCANNER:" + ",".join(sorted(codes - self.price_only)) if codes - self.price_only
               else self.refuse(o) or ("INSUFFICIENT_EXECUTION_HISTORY" if st.atr is None
                                       else "POSITION_OPEN" if st.opp is not None and st.opp.state in (ENTRY_READY, ENTERED)
                                       else ""))
        if why:
            return self._finish(st, o, now, INVALIDATED, NOT_ELIGIBLE, why)
        if st.opp is not None and st.opp.open:
            self._finish(st, st.opp, now, INVALIDATED, SUPERSEDED, "SUPERSEDED_BY_NEW_SIGNAL")
        st.opp = o
        if o.distance(last.close) > signal.max_distance_atr:
            o.move(now, EXTENDED, "EXTENDED", distance_atr=o.distance(last.close))
        if self.p.entry.model == "immediate":
            if self.baseline(o, last.close, now, Moment(self._age(ctx, st, o, now), self._can_enter(now))):
                self._submit(ctx, st, o, last)
            else:
                self._finish(st, o, now, o.state, o.outcome, o.reasons[-1], record_only=True)

    def _age(self, ctx: StrategyContext, st: _Stock, o: Setup, now: datetime) -> int:
        """Scanner candles since the confirmation, counted as the scanner counts them: the candle holding
        the moment is one more, until the session is over."""
        after = sum(1 for c in ctx.candles(st.inst.token, "SCANNER") if c.start > o.signal.confirmation_start)
        return after + (0 if now.astimezone(IST).time() >= SESSION_CLOSE else 1)

    def _can_enter(self, now: datetime) -> bool:
        return self.in_window(now.astimezone(IST).time()) and not self.gate.blocked(now)

    # ---- the execution candles ---------------------------------------------------------
    def _step(self, ctx: StrategyContext, st: _Stock, c: Candle, now: datetime) -> None:
        o = st.opp
        if o is None or not o.open:
            return
        if o.state == ENTRY_READY:
            pos = ctx.position(st.inst.token)
            if pos is None or pos.state != "OPEN":
                return
            o.move(now, ENTERED, "FILLED", entry=pos.entry_price, stop=pos.stop, target=pos.target)
        if o.state == ENTERED:
            o.holding += 1
            limit = self.p.risk.max_holding_candles
            if limit is not None and o.holding >= limit:
                ctx.exit(st.inst.token, "MAX_HOLDING")
            return
        if c.start < o.activated_at:
            return  # part of the confirmation, before the signal was known
        bar = Bar(c.start, candle_end(c), c.open, c.high, c.low, c.close, c.volume)
        decision = self.advance(o, bar, Moment(self._age(ctx, st, o, now), self._can_enter(now)))
        if decision is not None:
            self._submit(ctx, st, o, c)
        elif not o.open:
            self._record(st, o)

    def _submit(self, ctx: StrategyContext, st: _Stock, o: Setup, c: Candle) -> None:
        d, s = o.decision, o.signal
        sig = ctx.signal(
            st.inst.token, Direction.BULLISH if o.sign > 0 else Direction.BEARISH,
            StructureStop(level=d.stop, ref=PriceRef.TRADED), Target(rr=d.target_rr), quantity=self.p.risk.quantity,
            reason=self.entry_reason(o), candle=c,
            max_price=d.max_price, min_price=d.min_price, signal_id=s.id, entry_model=self.p.entry.model,
            scanner_timeframe=s.scanner_timeframe, execution_timeframe=self.p.execution.timeframe,
            level=s.level, scanner_atr=s.scanner_atr, execution_atr=o.atr, confirmation_time=s.confirmation_end.isoformat(),
            features=o.features(), decision_close=d.close, planned_stop=d.stop, **self.entry_facts(o))
        ok, why = ctx.submit(sig)
        if not ok:
            self._finish(st, o, ctx.now(), INVALIDATED, REJECTED, f"ORDER_REFUSED:{why}")

    # ---- the end of an opportunity -------------------------------------------------------
    def _finish(self, st: _Stock, o: Setup, at: datetime, state: str, outcome: str, reason: str,
                record_only: bool = False) -> None:
        if not record_only:
            o.end(at, state, outcome, reason)
        log.debug("%s %s: %s (%s)", st.inst.tradingsymbol, o.signal.id, outcome, reason)
        self._record(st, o)

    def _record(self, st: _Stock, o: Setup) -> None:
        st.finished.append(o)
        if st.opp is o:
            st.opp = None
        if self.journal is not None:
            self.journal.record_setup("V0", st.inst.token, st.inst.tradingsymbol, o.activated_at, o.outcome, o.reasons,
                                      {**o.details(), "config": self.config}, profile=self.profile.name)

    def snapshot(self, ctx: StrategyContext) -> dict:
        out = super().snapshot(ctx)
        active = [st.opp for st in self.stocks.values() if st.opp is not None]
        out["active_setups"] = len(active)
        out["stocks"] = [{"symbol": o.signal.symbol, "state": o.state, "signal": o.signal.id} for o in active]
        return out
