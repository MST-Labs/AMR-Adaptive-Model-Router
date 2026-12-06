"""Dynamic model registry overlay: what each alias actually resolved to, observed on every real run.

model-registry.json stays the reviewed baseline. This file (state/observed-models.json) only records
evidence with dates, flags drift, and temporarily removes an alias that Claude Code reports as missing.
It never enables a model the baseline disables.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

UNAVAILABLE_S = 6 * 3600
FAMILIES = ("haiku", "sonnet", "opus", "fable")


def _path(state: Path) -> Path:
    return state / "observed-models.json"


def load(state: Path) -> dict:
    try:
        return json.loads(_path(state).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(state: Path, data: dict):
    state.mkdir(parents=True, exist_ok=True)
    tmp = _path(state).with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, _path(state))


def family(model_id: str | None) -> str | None:
    return next((f for f in FAMILIES if f in (model_id or "").lower()), None)


def observe(state: Path, alias: str, expected_id: str, init_model: str | None, result: str,
            now: float | None = None) -> list[str]:
    """Record one run. Returns warnings (drift or wrong family) for the event log."""
    now = now or time.time()
    data = load(state)
    entry = data.get(alias, {"history": []})
    warnings = []
    if result == "model_unavailable":
        entry["unavailable_until"] = now + UNAVAILABLE_S
        warnings.append(f"alias '{alias}' reported unavailable; skipped for {UNAVAILABLE_S // 3600} h")
    elif init_model:
        seen = next((h for h in entry["history"] if h["model"] == init_model), None)
        if seen:
            seen.update(last=now, runs=seen["runs"] + 1)
        else:
            entry["history"].append({"model": init_model, "first": now, "last": now, "runs": 1})
        entry.update(current=init_model, expected=expected_id, checked=now,
                     drift=init_model != expected_id, wrong_family=family(init_model) != alias)
        if result == "success":
            entry.pop("unavailable_until", None)
        if entry["wrong_family"]:
            warnings.append(f"alias '{alias}' ran {init_model}, a different model family")
        elif entry["drift"] and not seen:
            warnings.append(f"alias '{alias}' now resolves to {init_model}; the registry says {expected_id}")
    data[alias] = entry
    _save(state, data)
    return warnings


def apply(state: Path, registry: dict, now: float | None = None) -> dict:
    """Overlay observations on the baseline registry (a new dict; the file on disk is not changed)."""
    now = now or time.time()
    for alias, entry in load(state).items():
        m = registry.get("models", {}).get(alias)
        if not m:
            continue
        if entry.get("current") and not entry.get("wrong_family"):
            m["resolved_id"] = entry["current"]
        m["observed"] = {k: entry.get(k) for k in ("current", "expected", "checked", "drift", "wrong_family")}
        if entry.get("unavailable_until", 0) > now:
            m["available"] = False
    return registry
