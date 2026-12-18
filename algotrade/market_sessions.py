"""Market sessions: named parts of the trading day, such as the opening.

The only place that knows when a session starts or ends. It answers two questions, for
any strategy: which session is it now, and may this strategy open a position in it?

- A session includes its start and excludes its end: 11:00:00 is already the next one.
- Only new entries are restricted. Data, indicators, setups, stops, targets, strategy
  exits and the square-off never ask this module anything.
- A strategy without ``allowed_sessions`` has no restriction at all, so it behaves exactly
  as it did before sessions existed. An empty list allows no entries.
- Sessions say nothing about holidays: that is the job of ``session.holidays``.

    [market_sessions.sessions.opening]
    start = "09:15"
    end = "11:00"

    [[strategies]]
    allowed_sessions = ["opening", "closing"]               # scalping and intraday
    allowed_sessions = { swing = ["opening"] }              # per profile, overnight ones too
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time

from .clock import IST, to_ist

OUTSIDE = "outside"  # label of a time that is in no session
BLOCKED = "session not allowed"  # every rejection by the filter starts with this
TIMEZONE = "Asia/Kolkata"  # the whole app runs on IST, see clock.py

DEFAULT_SESSIONS = {
    "opening": {"start": "09:15", "end": "11:00"},
    "mid": {"start": "11:00", "end": "12:30"},
    "closing": {"start": "12:30", "end": "15:30"},
}


@dataclass
class MarketSessionsConfig:
    """``[market_sessions]``. ``sessions`` replaces the default ones as a whole."""

    enabled: bool = True  # False: nobody's entries are restricted. Trades are labelled either way.
    timezone: str = TIMEZONE
    cancel_unfilled_entries: bool = True  # when the session an entry order was allowed in ends
    sessions: dict = field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_SESSIONS.items()})


@dataclass(frozen=True)
class MarketSession:
    name: str
    start: time
    end: time

    @property
    def hours(self) -> float:
        return (_minutes(self.end) - _minutes(self.start)) / 60


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _time(name: str, key: str, value) -> time:
    if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError(f"market session {name}: {key} must be \"HH:MM\", got {value!r}")
    return time.fromisoformat(value)


class MarketSessions:
    def __init__(self, cfg: MarketSessionsConfig | None = None, market_open: time = time(9, 15),
                 market_close: time = time(15, 30)):
        cfg = cfg or MarketSessionsConfig()
        for key in ("enabled", "cancel_unfilled_entries"):
            if not isinstance(getattr(cfg, key), bool):
                raise ValueError(f"market_sessions.{key} must be true or false")
        if cfg.timezone != TIMEZONE:
            raise ValueError(f"market_sessions.timezone must be {TIMEZONE!r}: the exchange and every time in this "
                             f"app use it, got {cfg.timezone!r}")
        if not isinstance(cfg.sessions, dict) or not cfg.sessions:
            raise ValueError("market_sessions.sessions needs at least one session")
        self.enabled, self.cancel_unfilled, self.market_open = cfg.enabled, cfg.cancel_unfilled_entries, market_open
        found = []
        for name, raw in cfg.sessions.items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", name) or name in (OUTSIDE, "all"):
                raise ValueError(f"market session name {name!r}: use lower case letters, digits, - and _, "
                                 f"but not 'all' or {OUTSIDE!r}")
            if not isinstance(raw, dict) or set(raw) != {"start", "end"}:
                raise ValueError(f"market session {name} needs exactly start and end")
            s = MarketSession(name, _time(name, "start", raw["start"]), _time(name, "end", raw["end"]))
            if s.start >= s.end:
                raise ValueError(f"market session {name}: start {raw['start']} must be before end {raw['end']}")
            if s.start < market_open or s.end > market_close:
                raise ValueError(f"market session {name} must be inside market hours, "
                                 f"{market_open:%H:%M} to {market_close:%H:%M}")
            found.append(s)
        self.sessions = sorted(found, key=lambda s: s.start)
        for a, b in zip(self.sessions, self.sessions[1:]):
            if b.start < a.end:
                raise ValueError(f"market sessions {a.name} and {b.name} overlap")

    @property
    def names(self) -> list[str]:
        """In the order of the day."""
        return [s.name for s in self.sessions]

    def at(self, ts: datetime) -> MarketSession | None:
        """The session at ``ts``, or None outside all of them. Any timezone; a time
        without one is IST."""
        t = to_ist(ts).time()
        return next((s for s in self.sessions if s.start <= t < s.end), None)

    def name_at(self, ts: datetime) -> str:
        s = self.at(ts)
        return s.name if s else OUTSIDE

    def bounds(self, name: str, day: date) -> tuple[datetime, datetime]:
        """Start (included) and end (excluded) of a session on ``day``."""
        s = next(s for s in self.sessions if s.name == name)
        return datetime.combine(day, s.start, IST), datetime.combine(day, s.end, IST)

    # ---- which sessions a strategy may enter in --------------------------------
    def check_names(self, names) -> frozenset[str]:
        if not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names):
            raise ValueError(f"allowed_sessions must be a list of session names, got {names!r}")
        unknown = sorted(set(names) - set(self.names))
        if unknown:
            raise ValueError(f"allowed_sessions has unknown sessions {unknown}; use {self.names}")
        return frozenset(names)

    def allowed(self, entry: dict, profile) -> frozenset[str] | None:
        """``allowed_sessions`` of a ``[[strategies]]`` entry on one trading profile. None: no
        restriction. A plain list is for profiles that are flat every day; an overnight
        profile must be named."""
        raw = entry.get("allowed_sessions")
        if isinstance(raw, dict):
            raw = raw.get(profile.name)
        elif raw is not None:
            names = self.check_names(raw)
            return None if profile.overnight else names
        return None if raw is None else self.check_names(raw)

    def check_entry(self, entry: dict, profiles: dict, selected: list[str]) -> None:
        """Refuses a setting that is wrong or would silently do nothing."""
        raw = entry.get("allowed_sessions")
        if isinstance(raw, dict):
            unknown = sorted(set(raw) - set(profiles))
            if unknown:
                raise ValueError(f"allowed_sessions names unknown trading profiles {unknown}")
            for names in raw.values():
                self.check_names(names)
        elif raw is not None:
            self.check_names(raw)
            used = [profiles[p] for p in selected if p in profiles]
            if used and all(p.overnight for p in used):
                name = used[0].name
                raise ValueError("allowed_sessions as a list is only for scalping and intraday. To restrict "
                                 f"{name} too, write allowed_sessions = {{ {name} = [...] }}")

    def gate(self, allowed: frozenset[str] | None) -> "EntryGate":
        return EntryGate(self, allowed)

    # ---- journal and replay ------------------------------------------------------
    def label(self, row: dict) -> None:
        """Adds the sessions of a trade's signal, entry and exit to its journal row."""
        for key in ("signal", "entry", "exit"):
            ts = row.get(f"{key}_ts")
            row[f"{key}_session"] = self.name_at(datetime.fromisoformat(ts)) if ts else None

    def replay_bar(self, minutes: int, available) -> int:
        """The longest bar, up to ``minutes``, that never contains a session boundary. Within
        a longer one nobody knows whether an entry came before or after it."""
        offsets = [_minutes(t) - _minutes(self.market_open) for s in self.sessions for t in (s.start, s.end)]
        return max(tf for tf in available if tf <= minutes and minutes % tf == 0 and not any(o % tf for o in offsets))


@dataclass(frozen=True)
class EntryGate:
    """One strategy's permission to open positions, asked when an order is about to go out."""

    sessions: MarketSessions
    allowed: frozenset[str] | None = None

    @property
    def active(self) -> bool:
        return self.sessions.enabled and self.allowed is not None

    def blocked(self, now: datetime) -> str:
        """Why no entry may be made at ``now``, or an empty text."""
        if not self.active:
            return ""
        name = self.sessions.name_at(now)
        return "" if name in self.allowed else f"{BLOCKED}: {name}"

    def expired(self, now: datetime) -> str:
        """Why an entry order that is still waiting must be cancelled, or an empty text."""
        return self.blocked(now) if self.sessions.cancel_unfilled else ""

    def check_bars(self, minutes: int) -> None:
        if self.active and self.sessions.replay_bar(minutes, range(1, minutes + 1)) != minutes:
            raise ValueError(f"{minutes}-minute bars contain a session boundary, so a replay can't tell which session "
                             "an entry was in; use shorter bars")


NO_GATE = EntryGate(MarketSessions())
