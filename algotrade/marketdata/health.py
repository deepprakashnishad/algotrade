"""Feed health: WebSocket connection state, stale instruments, missing candles."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime


class FeedState(str, enum.Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"


@dataclass
class HealthIssue:
    kind: str  # disconnected | stale | gap
    detail: str


@dataclass
class FeedHealth:
    stale_after_s: float = 10.0
    state: FeedState = FeedState.DISCONNECTED
    state_since_ns: int = 0
    last_tick_ns: dict[int, int] = field(default_factory=dict)
    watched: set[int] = field(default_factory=set)
    gaps: list[tuple[int, int, datetime]] = field(default_factory=list)  # token, tf, missing start
    disconnects: int = 0

    def set_state(self, state: FeedState, mono_ns: int) -> bool:
        changed = state != self.state
        if changed:
            if state is not FeedState.CONNECTED and self.state is FeedState.CONNECTED:
                self.disconnects += 1
            self.state = state
            self.state_since_ns = mono_ns
        return changed

    def watch(self, token: int) -> None:
        self.watched.add(token)

    def on_tick(self, token: int, mono_ns: int) -> None:
        self.last_tick_ns[token] = mono_ns

    def record_gap(self, token: int, tf: int, missing: list[datetime]) -> None:
        for m in missing:
            self.gaps.append((token, tf, m))

    def stale_tokens(self, mono_ns: int) -> list[int]:
        limit = int(self.stale_after_s * 1e9)
        return [t for t in self.watched if mono_ns - self.last_tick_ns.get(t, -limit - 1) > limit]

    def is_stale(self, token: int, mono_ns: int) -> bool:
        last = self.last_tick_ns.get(token)
        return last is None or mono_ns - last > int(self.stale_after_s * 1e9)

    def issues(self, mono_ns: int) -> list[HealthIssue]:
        out = []
        if self.state is not FeedState.CONNECTED:
            out.append(HealthIssue("disconnected", f"WebSocket {self.state.value}"))
        for t in self.stale_tokens(mono_ns):
            out.append(HealthIssue("stale", f"no ticks for token {t} in > {self.stale_after_s}s"))
        return out

    def entries_allowed(self, tokens: list[int], mono_ns: int) -> tuple[bool, str]:
        """New entries need a live connection and fresh data on every instrument involved."""
        if self.state is not FeedState.CONNECTED:
            return False, f"market data feed {self.state.value}"
        stale = [t for t in tokens if self.is_stale(t, mono_ns)]
        if stale:
            return False, f"stale market data for {stale}"
        return True, ""
