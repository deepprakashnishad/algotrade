"""Turns trading state (open positions, trades, stops) into JSON and back, so a
position held overnight survives the daily restart.

Only classes registered with ``@saved`` can be stored or loaded. A dataclass
field added after a row was written gets its default when that row is read.
"""

from __future__ import annotations

import enum
import json
from dataclasses import MISSING, fields, is_dataclass
from datetime import date, datetime

_CLASSES: dict[str, type] = {}


def saved(cls: type) -> type:
    """Allow instances of ``cls`` (a plain class, dataclass or enum) to be stored."""
    if _CLASSES.setdefault(cls.__name__, cls) is not cls:
        raise ValueError(f"two saved classes are called {cls.__name__}")
    return cls


def dumps(obj) -> str:
    return json.dumps(_encode(obj))


def loads(text: str):
    return _decode(json.loads(text))


def _encode(o):
    if isinstance(o, enum.Enum):
        _known(type(o))
        return {"$enum": type(o).__name__, "v": o.value}
    if o is None or isinstance(o, (bool, int, float, str)):
        return o
    if isinstance(o, datetime):
        return {"$datetime": o.isoformat()}
    if isinstance(o, date):
        return {"$date": o.isoformat()}
    if isinstance(o, list):
        return [_encode(x) for x in o]
    if isinstance(o, (tuple, set)):
        return {f"${type(o).__name__}": [_encode(x) for x in o]}
    if isinstance(o, dict):  # as pairs: keys need not be strings
        return {"$dict": [[_encode(k), _encode(v)] for k, v in o.items()]}
    _known(type(o))
    values = {f.name: getattr(o, f.name) for f in fields(o)} if is_dataclass(o) else vars(o)
    return {"$class": type(o).__name__, "v": {k: _encode(v) for k, v in values.items()}}


def _known(cls: type) -> None:
    if _CLASSES.get(cls.__name__) is not cls:
        raise TypeError(f"{cls.__name__} is not registered with @saved")


def _decode(o):
    if isinstance(o, list):
        return [_decode(x) for x in o]
    if not isinstance(o, dict):
        return o
    kind = next(iter(o))
    v = o[kind]
    match kind:
        case "$datetime":
            return datetime.fromisoformat(v)
        case "$date":
            return date.fromisoformat(v)
        case "$tuple":
            return tuple(_decode(x) for x in v)
        case "$set":
            return {_decode(x) for x in v}
        case "$dict":
            return {_decode(k): _decode(x) for k, x in v}
        case "$enum":
            return _CLASSES[v](o["v"])
        case "$class":
            return _build(_CLASSES[v], {k: _decode(x) for k, x in o["v"].items()})
    raise ValueError(f"unknown saved value {kind!r}")


def _build(cls: type, values: dict):
    obj = cls.__new__(cls)
    if is_dataclass(cls):
        names = {f.name for f in fields(cls)}
        values = {k: v for k, v in values.items() if k in names}
        for f in fields(cls):
            if f.name not in values:
                if f.default is not MISSING:
                    values[f.name] = f.default
                elif f.default_factory is not MISSING:
                    values[f.name] = f.default_factory()
                else:
                    raise ValueError(f"saved {cls.__name__} has no {f.name}")
    for k, v in values.items():
        object.__setattr__(obj, k, v)  # works for frozen dataclasses too
    return obj
