"""Alerting. CRITICAL alerts (failed square-off, broker mismatch) must reach a human.

Telegram is optional; the log alerter is always on. Sending happens on a
background thread so an alert never blocks the trading loop.
"""

from __future__ import annotations

import enum
import json
import logging
import queue
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

log = logging.getLogger("algotrade.alerts")


class Level(str, enum.Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass
class Alert:
    level: Level
    title: str
    detail: str = ""
    at: datetime | None = None


class Alerter(Protocol):
    def send(self, alert: Alert) -> None: ...


class LogAlerter:
    def send(self, alert: Alert) -> None:
        lvl = {Level.INFO: logging.INFO, Level.WARNING: logging.WARNING, Level.CRITICAL: logging.CRITICAL}
        log.log(lvl[alert.level], "ALERT %s: %s %s", alert.level.value, alert.title, alert.detail)


class MemoryAlerter:
    """Collects alerts; used in tests and for the status display."""

    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.alerts.append(alert)

    def titles(self, level: Level | None = None) -> list[str]:
        return [a.title for a in self.alerts if level is None or a.level == level]


class TelegramAlerter:
    def __init__(self, token: str, chat_id: str, min_level: Level = Level.WARNING):
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._chat_id = chat_id
        self._min = min_level
        self._q: queue.Queue[Alert] = queue.Queue()
        threading.Thread(target=self._run, name="telegram-alerts", daemon=True).start()

    def send(self, alert: Alert) -> None:
        order = [Level.INFO, Level.WARNING, Level.CRITICAL]
        if order.index(alert.level) >= order.index(self._min):
            self._q.put(alert)

    def _run(self) -> None:
        while True:
            a = self._q.get()
            icon = {"CRITICAL": "🚨", "WARNING": "⚠️", "INFO": "ℹ️"}[a.level.value]
            text = f"{icon} {a.title}\n{a.detail}".strip()
            data = urllib.parse.urlencode({"chat_id": self._chat_id, "text": text}).encode()
            try:
                urllib.request.urlopen(self._url, data=data, timeout=10).read()
            except Exception as exc:  # never let alerting crash anything
                log.error("Telegram alert failed: %s (%s)", exc, json.dumps(a.title))


class CompositeAlerter:
    def __init__(self, *alerters: Alerter):
        self.alerters = list(alerters)

    def send(self, alert: Alert) -> None:
        for a in self.alerters:
            try:
                a.send(alert)
            except Exception:
                log.exception("alerter %r failed", a)
