"""Intraday risk limits: entry window, trade count, daily loss, open positions,
cooldown, no averaging, kill switch. State persists per trading day.

Restart safety
- Counters (trades, realized P&L, cooldown timestamps, kill switch) are loaded
  from SQLite for today.
- The limits in force are locked for the day on first start: a restart with a
  looser config cannot loosen today's limits (the stricter value wins).
- ``reconcile_with_broker`` lets the broker's own numbers raise the counters if
  local state was lost (e.g. crash before a write landed).
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import datetime

from ..alerts import Alert, Alerter, Level
from ..clock import Clock
from ..config import RiskConfig, SessionConfig
from .store import DailyState, RiskStore

log = logging.getLogger("algotrade.risk")

# For each limit, which direction is "stricter".
_STRICTER_MIN = ("max_trades_per_day", "max_daily_loss", "max_open_positions", "max_order_value",
                 "max_total_exposure", "max_aggregate_risk")
_STRICTER_MAX = ("cooldown_seconds",)


class RiskManager:
    def __init__(self, cfg: RiskConfig, session: SessionConfig, store: RiskStore, clock: Clock, alerter: Alerter):
        self.cfg = RiskConfig(**asdict(cfg))
        self.session = session
        self.store = store
        self.clock = clock
        self.alerter = alerter
        self.pending_entries = 0
        self.unrealized = 0.0
        self.block_reason: str | None = None  # non-persistent block (e.g. square-off phase, mismatch)
        self.state = self._load(clock.now())

    # ---- day handling -----------------------------------------------------
    def _load(self, now: datetime) -> DailyState:
        day = now.date().isoformat()
        s = self.store.load(day)
        if s.limits:
            for k in _STRICTER_MIN:
                if k in s.limits:
                    setattr(self.cfg, k, min(getattr(self.cfg, k), s.limits[k]))
            for k in _STRICTER_MAX:
                if k in s.limits:
                    setattr(self.cfg, k, max(getattr(self.cfg, k), s.limits[k]))
            log.info("Loaded today's risk state: %s trades, realized %.2f, kill=%s", s.trades, s.realized, s.kill)
        s.limits = {k: getattr(self.cfg, k) for k in _STRICTER_MIN + _STRICTER_MAX}
        self.store.save(s, sync=True)
        return s

    def ensure_day(self) -> None:
        now = self.clock.now()
        if now.date().isoformat() != self.state.day:
            self.pending_entries = 0
            self.block_reason = None
            self.state = self._load(now)

    # ---- checks -----------------------------------------------------------
    def check_entry(self, now: datetime, open_positions: int, pending_entries: int, averaging: bool,
                    unrealized: float, open_risk: float = 0.0, new_risk: float = 0.0,
                    open_exposure: float = 0.0, new_exposure: float = 0.0) -> str | None:
        """Returns a rejection reason, or None if a new entry is allowed."""
        self.ensure_day()
        s, c, t = self.state, self.cfg, now.time()
        if s.kill:
            return f"kill switch active: {s.kill_reason}"
        if self.block_reason:
            return f"entries blocked: {self.block_reason}"
        if t < self.session.first_entry:
            return f"before first entry time {self.session.first_entry}"
        if t >= self.session.last_entry:
            return f"after last entry time {self.session.last_entry}"
        if averaging:
            return "averaging disabled: a position or order already exists for this instrument"
        if s.trades + pending_entries >= c.max_trades_per_day:
            return f"max trades per day reached ({c.max_trades_per_day})"
        if open_positions >= c.max_open_positions:
            return f"max simultaneous positions reached ({c.max_open_positions})"
        if open_exposure + new_exposure > c.max_total_exposure:
            return f"max total exposure: {open_exposure + new_exposure:.0f} > {c.max_total_exposure:.0f}"
        if open_risk + new_risk > c.max_aggregate_risk:
            return f"max aggregate risk: {open_risk + new_risk:.0f} > {c.max_aggregate_risk:.0f}"
        if s.realized + unrealized <= -c.max_daily_loss:
            return f"daily loss limit reached ({s.realized + unrealized:.2f})"
        last = max(s.last_entry_ts or 0, s.last_exit_ts or 0)
        if last and now.timestamp() - last < c.cooldown_seconds:
            return f"cooldown: {c.cooldown_seconds - (now.timestamp() - last):.0f}s remaining"
        return None

    def update_unrealized(self, unrealized: float) -> bool:
        """Returns True the first time the daily loss limit is breached (kill switch trips)."""
        self.unrealized = unrealized
        total = self.state.realized + unrealized
        if not self.state.kill and total <= -self.cfg.max_daily_loss:
            self.trip(f"daily loss limit: P&L {total:.2f} <= -{self.cfg.max_daily_loss:.2f}")
            return True
        return False

    # ---- events -----------------------------------------------------------
    def on_entry_sent(self, now: datetime) -> None:
        self.pending_entries += 1
        self.state.last_entry_ts = now.timestamp()
        self.store.save(self.state)

    def on_entry_abandoned(self) -> None:
        self.pending_entries = max(0, self.pending_entries - 1)

    def on_entry_filled(self, now: datetime) -> None:
        self.pending_entries = max(0, self.pending_entries - 1)
        self.state.trades += 1
        self.store.save(self.state)

    def on_trade_closed(self, now: datetime, net_pnl: float, charges: float, record=None) -> None:
        """``net_pnl``: today's part of the result. For a position held overnight that
        leaves out what earlier days already counted; ``record`` has the whole trade."""
        self.state.realized += net_pnl
        self.state.charges += charges
        self.state.last_exit_ts = now.timestamp()
        self.store.save(self.state)
        if record is not None:
            self.store.journal(self.state.day, record)
        if self.state.realized <= -self.cfg.max_daily_loss and not self.state.kill:
            self.trip(f"daily loss limit: realized {self.state.realized:.2f}")

    def trip(self, reason: str) -> None:
        """Kill switch: no more entries today, survives restarts."""
        self.state.kill = True
        self.state.kill_reason = reason
        self.store.save(self.state, sync=True)
        self.alerter.send(Alert(Level.CRITICAL, "Kill switch: trading stopped for today", reason))

    def block(self, reason: str) -> None:
        if self.block_reason != reason:
            self.block_reason = reason
            log.warning("entries blocked: %s", reason)

    def unblock(self) -> None:
        self.block_reason = None

    def reconcile_with_broker(self, broker_trades: int | None, broker_realized: float | None) -> None:
        """Take the more conservative of local and broker-derived numbers."""
        changed = False
        if broker_trades is not None and broker_trades > self.state.trades:
            log.warning("broker shows %d entries today, local %d; using broker", broker_trades, self.state.trades)
            self.state.trades = broker_trades
            changed = True
        if broker_realized is not None and broker_realized < self.state.realized:
            log.warning("broker realized %.2f < local %.2f; using broker", broker_realized, self.state.realized)
            self.state.realized = broker_realized
            changed = True
        if changed:
            self.store.save(self.state, sync=True)
            if self.state.realized <= -self.cfg.max_daily_loss and not self.state.kill:
                self.trip(f"daily loss limit (broker reconcile): {self.state.realized:.2f}")
