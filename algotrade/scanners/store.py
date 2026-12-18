"""Saved scanners and pipelines.

``ScannerStore`` keeps them in one JSON file. Only ``_read`` and ``_write`` know that: a database
replaces these two, and nothing else has to change.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from pathlib import Path

from ..opportunity_scan import symbols_from
from . import kinds

VERSION = 1
UNIVERSES = ("fno", "watchlist", "studied", "own")
MAX_STEPS = 20
MAX_SAVED = 200


class StoreError(Exception):
    """The file can't be used; it is left as it is."""


class ScannerStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    # --------------------------------------------------------------- storage
    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": VERSION, "scanners": [], "pipelines": []}
        except (OSError, ValueError) as exc:
            raise StoreError(f"{self.path} can't be read ({type(exc).__name__}). "
                             "Repair it, or move it away to start again") from None
        if not isinstance(data, dict) or data.get("version") != VERSION \
                or not all(isinstance(data.get(k), list) for k in ("scanners", "pipelines")):
            raise StoreError(f"{self.path} is not a scanner file of version {VERSION}")
        return data

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = self.path.with_suffix(".tmp")
        new.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(new, self.path)  # a crash leaves the old file, never half of the new one

    # --------------------------------------------------------------- reading
    def all(self) -> dict:
        """``{"scanners": [...], "pipelines": [...]}``, in the order they were made."""
        with self._lock:
            data = self._read()
        return {"scanners": data["scanners"], "pipelines": data["pipelines"]}

    # ---------------------------------------------------------------- saving
    def save_scanner(self, body: dict) -> dict:
        """With ``id`` it replaces that scanner, in every pipeline that uses it too."""
        k = kinds.get(body.get("kind"))
        return self._save("scanners", body, {"kind": k.id, "params": k.clean(body.get("params") or {})})

    def save_pipeline(self, body: dict) -> dict:
        return self._save("pipelines", body, plan(body))

    def _save(self, table: str, body: dict, values: dict) -> dict:
        name, id_ = body.get("name"), body.get("id")
        name = re.sub(r"\s+", " ", name).strip() if isinstance(name, str) else ""
        if not 1 <= len(name) <= 60:
            raise ValueError("give it a name of at most 60 characters")
        with self._lock:
            data = self._read()
            rows = data[table]
            if any(r["name"].casefold() == name.casefold() and r["id"] != id_ for r in rows):
                raise ValueError(f"the name {name!r} is already used")
            if table == "pipelines" and (missing := set(values["steps"]) - {s["id"] for s in data["scanners"]}):
                raise ValueError(f"no scanner {', '.join(sorted(missing))}")
            row = {"id": id_ or secrets.token_hex(4), "name": name, **values}
            if id_:
                at = next((i for i, r in enumerate(rows) if r["id"] == id_), None)
                if at is None:
                    raise KeyError(id_)
                rows[at] = row
            elif len(rows) >= MAX_SAVED:
                raise ValueError(f"at most {MAX_SAVED} can be saved")
            else:
                rows.append(row)
            self._write(data)
        return row

    def delete_scanner(self, id_: str) -> None:
        self._delete("scanners", id_)

    def delete_pipeline(self, id_: str) -> None:
        self._delete("pipelines", id_)

    def _delete(self, table: str, id_: str) -> None:
        with self._lock:
            data = self._read()
            if table == "scanners" and (used := [p["name"] for p in data["pipelines"] if id_ in p["steps"]]):
                raise ValueError(f"it is used in {', '.join(used)}; remove it there first")
            rest = [r for r in data[table] if r["id"] != id_]
            if len(rest) == len(data[table]):
                raise KeyError(id_)
            self._write({**data, table: rest})


def plan(body: dict) -> dict:
    """The part of a pipeline that can be run: which stocks, and which scanners in which order."""
    universe, steps = body.get("universe", "fno"), body.get("steps")
    if universe not in UNIVERSES:
        raise ValueError(f"universe must be one of {', '.join(UNIVERSES)}")
    if not isinstance(steps, list) or not steps or not all(isinstance(s, str) for s in steps):
        raise ValueError("choose at least one scanner")
    if len(set(steps)) < len(steps):
        raise ValueError("a scanner can be used only once in a pipeline")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"at most {MAX_STEPS} scanners in a pipeline")
    symbols = [s.removeprefix("NSE:") for s in symbols_from(body.get("symbols") or [])] if universe == "own" else []
    return {"universe": universe, "symbols": symbols, "steps": steps}
