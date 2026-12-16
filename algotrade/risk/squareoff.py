"""Mandatory square-off with confirmation.

At the configured square-off time (validated to be before Zerodha's auto
square-off), or when the kill switch trips:
1. block new entries and cancel unfilled entry orders,
2. place exits for every open position,
3. poll the BROKER's positions until every MIS position is flat. Our own
   bookkeeping is never taken as proof,
4. any broker position we don't track is adopted and exited too,
5. if not confirmed flat by the deadline, raise CRITICAL alerts and keep
   alerting (and retrying) until it is.
After confirmation it keeps watching, so a late fill can't leave a position open.
"""

from __future__ import annotations

import enum
import logging
from datetime import datetime, timedelta

from ..alerts import Alert, Alerter, Level
from ..clock import Clock, at
from ..config import SessionConfig
from ..execution.broker import Broker, BrokerError
from ..models import BrokerPosition
from .manager import RiskManager

log = logging.getLogger("algotrade.squareoff")


class Phase(str, enum.Enum):
    IDLE = "IDLE"
    FLATTENING = "FLATTENING"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"


class SquareOffManager:
    CHECK_EVERY_S = 2.0
    WATCH_EVERY_S = 30.0
    REALERT_EVERY_S = 60.0

    def __init__(self, engine, broker: Broker, risk: RiskManager, session: SessionConfig, clock: Clock,
                 alerter: Alerter):
        self.engine = engine
        self.broker = broker
        self.risk = risk
        self.session = session
        self.clock = clock
        self.alerter = alerter
        self.phase = Phase.IDLE
        self.reason = ""
        self.deadline: datetime | None = None
        self._next_check: datetime | None = None
        self._last_alert: datetime | None = None
        self.scheduled_done_day: str | None = None
        self.unconfirmed: list[BrokerPosition] = []

    def square_off_at(self, now: datetime) -> datetime:
        return at(now.date(), self.session.square_off.strftime("%H:%M:%S"))

    def start(self, reason: str) -> None:
        now = self.clock.now()
        log.warning("SQUARE-OFF started: %s", reason)
        self.reason = reason
        self.risk.block(f"square-off in progress ({reason})")
        self.engine.cancel_pending_entries()
        self.engine.flatten_all(f"SQUAREOFF:{reason}")
        if self.phase in (Phase.IDLE, Phase.CONFIRMED):
            self.deadline = now + timedelta(seconds=self.session.square_off_confirm_timeout_s)
        self.phase = Phase.FLATTENING if self.phase is not Phase.FAILED else Phase.FAILED
        self._next_check = now  # check on next timer
        self.alerter.send(Alert(Level.INFO, "Square-off started", reason))

    def on_timer(self) -> None:
        now = self.clock.now()
        today = now.date().isoformat()
        if now >= self.square_off_at(now) and self.scheduled_done_day != today:
            self.scheduled_done_day = today
            self.start("scheduled intraday square-off")
            return
        if self.phase is Phase.IDLE or self._next_check is None or now < self._next_check:
            return
        self._check(now)

    def _check(self, now: datetime) -> None:
        try:
            broker_pos = self.broker.positions()
        except BrokerError as exc:
            broker_pos = None
            log.error("positions check failed: %s", exc)
        if broker_pos is None:
            open_pos = None
        else:
            open_pos = [p for p in broker_pos if p.product == "MIS" and p.net_qty != 0]
        if open_pos is not None:
            self.unconfirmed = open_pos
        flat = open_pos == [] and not self.engine.has_live_orders()

        if flat:
            if self.phase is not Phase.CONFIRMED:
                self.alerter.send(Alert(Level.INFO, "Square-off confirmed: all MIS positions flat at broker",
                                        self.reason))
                log.info("square-off confirmed flat")
            self.phase = Phase.CONFIRMED
            self._next_check = now + timedelta(seconds=self.WATCH_EVERY_S)
            return

        if self.phase is Phase.CONFIRMED:
            # Something reappeared after confirmation (late fill, manual trade).
            self.alerter.send(Alert(Level.CRITICAL, "Position re-opened after square-off",
                                    _describe(open_pos)))
            self.deadline = now + timedelta(seconds=self.session.square_off_confirm_timeout_s)
            self.phase = Phase.FLATTENING

        # Make sure everything the broker shows is being exited.
        if open_pos:
            tracked = self.engine.tracked_net()
            for bp in open_pos:
                mine = tracked.get(bp.instrument.token, 0)
                diff = bp.net_qty - mine
                # Only adopt exposure the broker has *beyond* what we track, in the same
                # direction. A smaller broker qty just means our fill updates lag.
                if diff != 0 and (diff > 0) == (bp.net_qty > 0) and abs(bp.net_qty) > abs(mine):
                    self.engine.adopt(BrokerPosition(bp.instrument, diff, bp.avg_price, bp.product),
                                      "found open at broker during square-off")
        self.engine.flatten_all(f"SQUAREOFF:{self.reason}")

        if self.deadline and now >= self.deadline:
            if self.phase is not Phase.FAILED:
                self.phase = Phase.FAILED
                self._last_alert = None
            if self._last_alert is None or (now - self._last_alert).total_seconds() >= self.REALERT_EVERY_S:
                self._last_alert = now
                self.alerter.send(Alert(
                    Level.CRITICAL, "SQUARE-OFF FAILED: positions still open. Close them manually in Kite NOW",
                    _describe(open_pos) if open_pos is not None else "could not read positions from broker"))
        self._next_check = now + timedelta(seconds=self.CHECK_EVERY_S)


def _describe(positions: list[BrokerPosition] | None) -> str:
    if not positions:
        return "(none)"
    return ", ".join(f"{p.instrument.tradingsymbol} {p.net_qty:+d}" for p in positions)
