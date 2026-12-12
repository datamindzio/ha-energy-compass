"""Opt-in diagnostic dump of one planner run (setting `snapshot_dump`, S-003, ADR-0009).

One JSON file per `runtime.compute`, in the snapshot v1 format, under
`<HA config dir>/energy_compass_snapshots/<UTC yyyymmddThhmmssZ>.json`. The file holds what
the engine was given (the `Problem` before the fallback ladder, `CompassSettings`, solver
budgets) and what it returned (plan, per-slot flows, MC(t) with levels). Nothing else is
written: the engine `Problem` carries no entity ids, tokens, addresses or coordinates, and
this module never reads the Home Assistant states or configuration.

The dump runs in the executor job of `compute`, after the plan is final. It must never
change the plan: any failure is logged as a warning and swallowed.
"""

from __future__ import annotations

import json
import logging
import os
import platform
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .engine.dispatch_policy import reserve_fallback
from .engine.models import CompassSettings, Plan, Problem
from .settings import VERSION as MANIFEST_VERSION

LOGGER = logging.getLogger(__name__)

DIRNAME = "energy_compass_snapshots"
SCHEMA_VERSION = 1


def _rung(given: Problem, solved: Problem) -> str:
    """Which rung of `solve_released` produced `solved`."""
    if solved == given:
        return "as_is"
    if solved == reserve_fallback(given):
        return "reserve_fallback"
    return "uncommitted_fallback"


def build_snapshot(
    *,
    given: Problem,
    solved: Problem,
    plan: Plan,
    compass: CompassSettings,
    opportunities,
    values: dict,
    captured_at: datetime,
    elapsed_s: float,
) -> dict:
    """The snapshot v1 document, JSON-shaped except for datetimes (see `_default`)."""
    import scipy  # deferred: the engine already depends on it, the dump need not at import

    plan_fields = asdict(plan)
    flows = plan_fields.pop("flows")
    return {
        "schema_version": SCHEMA_VERSION,
        "captured_at": captured_at.isoformat(),
        "source": {
            "integration": "ha-energy-compass",
            "version": MANIFEST_VERSION,
            "scipy": scipy.__version__,
            "python": platform.python_version(),
            "machine": platform.machine(),
        },
        "request": {
            "schema_version": SCHEMA_VERSION,
            "problem": asdict(given),
            "compass": asdict(compass),
            "solver": {
                "solve_time_limit_s": values["solve_time_limit_s"],
                "total_time_limit_s": values["total_time_limit_s"],
            },
        },
        "expected": {
            "schema_version": SCHEMA_VERSION,
            "core_version": f"ha-{MANIFEST_VERSION}",
            "engine_source": f"ha-energy-compass {MANIFEST_VERSION}",
            "rung": _rung(given, solved),
            "plan": plan_fields,
            "slots": [
                {"start": slot.start, "end": slot.end, "flow": flow}
                for slot, flow in zip(solved.slots, flows, strict=True)
            ],
            "opportunities": [
                {
                    "start": item.start,
                    "end": item.end,
                    "mc_per_kwh": item.cost_per_kwh,
                    "level": item.level,
                }
                for item in opportunities
            ],
        },
        "elapsed_s": elapsed_s,
    }


def _default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not serializable")


def _write(folder: Path, captured_at: datetime, text: str) -> Path:
    """Write `text` to a new final-named file through a temp file and a rename."""
    folder.mkdir(parents=True, exist_ok=True)
    stamp = captured_at.astimezone(UTC).replace(microsecond=0)
    while (target := folder / f"{stamp:%Y%m%dT%H%M%SZ}.json").exists():
        stamp += timedelta(seconds=1)  # two runs in one second never overwrite
    temp = folder / f".{target.name}.tmp"
    try:
        with temp.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return target


def dump_snapshot(folder: str | Path, captured_at: datetime, **parts) -> None:
    """Write one snapshot; log a warning and return on any failure (the plan is unaffected)."""
    try:
        document = build_snapshot(captured_at=captured_at, **parts)
        text = json.dumps(document, default=_default, allow_nan=False, indent=1)
        _write(Path(folder), captured_at, text + "\n")
    except Exception as err:  # noqa: BLE001 - a dump must never break the plan
        LOGGER.warning(
            "Energy Compass snapshot dump failed: %s: %s", type(err).__name__, err
        )
