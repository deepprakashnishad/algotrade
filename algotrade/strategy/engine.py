"""Routes market data events to strategies and forwards their signals.

Strategy exceptions are contained: a strategy that keeps failing is disabled and
an alert is raised, but the rest of the system (exits, square-off) keeps running.
"""

from __future__ import annotations

import importlib
import logging
from datetime import time
from typing import Callable, Iterable

from ..alerts import Alert, Alerter, Level
from ..clock import Clock
from ..marketdata.store import MarketDataStore
from ..models import Candle, Tick
from .base import ExecutionPort, Signal, Strategy, StrategyContext

log = logging.getLogger("algotrade.strategy")

MAX_ERRORS = 3


class StrategyEngine:
    def __init__(self, store: MarketDataStore, clock: Clock, port: ExecutionPort,
                 on_signal: Callable[[Signal], None], alerter: Alerter):
        self.store = store
        self.clock = clock
        self.port = port
        self.on_signal = on_signal
        self.alerter = alerter
        self.strategies: list[Strategy] = []
        self._ctx: dict[str, StrategyContext] = {}
        self._errors: dict[str, int] = {}
        self.disabled: set[str] = set()

    def add(self, strategy: Strategy) -> None:
        if any(s.name == strategy.name for s in self.strategies):
            raise ValueError(f"duplicate strategy name {strategy.name}")
        for tok in strategy.tokens:
            have = set(self.store.timeframes(tok))
            missing = set(strategy.timeframes) - have
            if missing:
                raise ValueError(f"{strategy.name}: timeframes {sorted(missing)} not subscribed for token {tok}")
        self.strategies.append(strategy)
        self._ctx[strategy.name] = StrategyContext(strategy, self.store, self.clock, self.port)

    def context(self, name: str) -> StrategyContext:
        return self._ctx[name]

    def start(self) -> None:
        for s in self.strategies:
            self._call(s, s.on_start, self._ctx[s.name])

    def on_candle(self, candle: Candle, trigger_ns: int) -> None:
        for s in self.strategies:
            if s.name in self.disabled or candle.timeframe not in s.timeframes or candle.token not in s.tokens:
                continue
            ctx = self._ctx[s.name]
            ctx.trigger_ns = trigger_ns
            self._emit(s, self._call(s, s.on_candle, ctx, candle))

    def on_tick(self, tick: Tick) -> None:
        for s in self.strategies:
            if s.name in self.disabled or not s.tick_based or tick.token not in s.tokens:
                continue
            ctx = self._ctx[s.name]
            ctx.trigger_ns = tick.recv_mono_ns
            self._emit(s, self._call(s, s.on_tick, ctx, tick))

    def notify_closed(self, strategy: str, token: int, net_pnl: float, reason: str, record=None) -> None:
        s = self.get(strategy)
        if s:
            self._call(s, s.on_position_closed, self._ctx[s.name], token, net_pnl, reason, record)

    def get(self, name: str) -> Strategy | None:
        return next((x for x in self.strategies if x.name == name), None)

    def on_batch_end(self) -> None:
        for s in self.strategies:
            if s.name not in self.disabled:
                self._call(s, s.on_batch_end, self._ctx[s.name])

    def on_data_gap(self, token: int, timeframe: int, missing: list) -> None:
        for s in self.strategies:
            if token in s.tokens and timeframe in s.timeframes and s.name not in self.disabled:
                self._call(s, s.on_data_gap, self._ctx[s.name], token, timeframe, missing)

    def on_backfill(self, token: int) -> None:
        for s in self.strategies:
            if token in s.tokens and s.name not in self.disabled:
                self._call(s, s.on_backfill, self._ctx[s.name], token)

    def command(self, strategy: str, command: str, args: dict):
        s = self.get(strategy)
        if s is None:
            raise ValueError(f"unknown strategy {strategy}")
        return s.on_command(self._ctx[s.name], command, args)  # errors go back to the caller

    def snapshots(self) -> dict:
        out = {}
        for s in self.strategies:
            try:
                out[s.name] = s.snapshot(self._ctx[s.name])
            except Exception as exc:
                log.exception("snapshot of %s failed", s.name)
                out[s.name] = {"error": repr(exc)}
        return out

    def _emit(self, s: Strategy, out) -> None:
        if out is None:
            return
        signals: Iterable[Signal] = [out] if isinstance(out, Signal) else out
        now_t: time = self.clock.now().time()
        for sig in signals:
            if not isinstance(sig, Signal):
                log.error("%s returned %r, expected Signal", s.name, sig)
                continue
            if not s.in_window(now_t):
                log.info("%s signal outside strategy window at %s: dropped", s.name, now_t)
                self.on_dropped(sig)
                continue
            self.on_signal(sig)

    def on_dropped(self, sig: Signal) -> None:
        """A returned signal was outside the strategy's entry window."""

    def _call(self, s: Strategy, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:
            n = self._errors[s.name] = self._errors.get(s.name, 0) + 1
            log.exception("strategy %s raised", s.name)
            if n >= MAX_ERRORS:
                self.disabled.add(s.name)
                self.alerter.send(Alert(Level.CRITICAL, f"Strategy {s.name} disabled",
                                        f"{n} errors, last: {exc!r}. Open positions are still managed."))
            else:
                self.alerter.send(Alert(Level.WARNING, f"Strategy {s.name} error", repr(exc)))
            return None


def load_strategy_class(path: str) -> type[Strategy]:
    """``package.module:ClassName``"""
    mod, _, cls = path.partition(":")
    klass = getattr(importlib.import_module(mod), cls)
    if not (isinstance(klass, type) and issubclass(klass, Strategy)):
        raise TypeError(f"{path} is not a Strategy subclass")
    return klass
