"""S-003 acceptance: the opt-in planner snapshot dump (ADR-0009 §Decision 2, ems repo).

Contract: `tests/snapshot_schemas/*.v1.schema.json` (verbatim copies of `api/core/` in the
ems repo; refresh them there first if the contract moves) and ADR-0009.

The option is the boolean setting `snapshot_dump` (default off; any options-flow group), edited in the options flow like every other setting, stored in
`config["settings"]["snapshot_dump"]`. When on, every `runtime.compute` writes one file
`<HA config dir>/energy_compass_snapshots/<UTC yyyymmddThhmmssZ>.json` (snapshot v1).

Everything is driven the way production drives it: a real config entry, the coordinator's
`async_recalculate()`, and the HA config dir pointed at `tmp_path`. The tests spy on the
engine seam (`solve_released`, `analyze_consumption`) to learn what the plan was, and never
look at how the dump is implemented.

Criteria (S-003):
  c1  option off (default, or absent) -> no file, results unchanged.
  c2  option on -> a complete file: full planner input, settings, timestamp, plan, MC(t), levels.
  c3  the file carries no HA entity ids, tokens, IP addresses or coordinates beyond 2 decimals.
Failure mode: a write failure is a WARNING and never touches the plan.
"""

import json
import logging
import os
import pathlib
import platform
import re
import shutil
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.util import dt as dt_util
from jsonschema import Draft202012Validator
from pytest_homeassistant_custom_component.common import MockConfigEntry
from referencing import Registry, Resource

from custom_components.energy_compass import coordinator as coordinator_module
from custom_components.energy_compass import runtime as runtime_module
from custom_components.energy_compass.config_models import PriceSource
from custom_components.energy_compass.settings import (
    BOOLEANS,
    default_configuration,
)
from custom_components.energy_compass.sources.bindings import (
    EntityBinding,
    IntervalBinding,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMAS = pathlib.Path(__file__).resolve().parent / "snapshot_schemas"
COMPONENT = ROOT / "custom_components" / "energy_compass"
DIRNAME = "energy_compass_snapshots"
FILENAME = re.compile(r"^\d{8}T\d{6}Z\.json$")
VERSION = json.loads((COMPONENT / "manifest.json").read_text())["version"]
NOW = "2026-09-17T10:00:00+00:00"

# Red-first (T-013 implements the option): until `snapshot_dump` exists the suite is an expected
# failure, so the PR carrying these tests keeps CI green. The moment the option lands the marker
# switches itself off and every check is enforced for real; do not remove it by hand.
pytestmark = pytest.mark.xfail(
    "snapshot_dump" not in BOOLEANS,
    reason="S-003 snapshot_dump option not implemented yet (T-013)",
    strict=False,
)

# Values that must never reach a dump (c3).
LAT, LON = 52.229676, 21.012229
IP_INTERNAL = "192.168.1.50"
IP_STATE = "10.0.0.7"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.LLAT-s3cr3t-Zm9vYmFy"
ENTITIES = ("sensor.market", "input_number.limit")


# ------------------------------------------------------------------ harness


def _config(dump):
    """4 h horizon, a price forecast from `sensor.market`, a grid limit from a helper."""
    config = default_configuration("EUR", "UTC")
    config["settings"].update(
        horizon_hours=4,
        display_horizon_hours=4,
        reference_horizon_hours=4,
        cheap_percentile=50,
    )
    config["helpers"]["grid_import_kw"] = {
        "entity": {"entity_id": "input_number.limit"},
        "unit": "kW",
        "max_age_seconds": None,
    }
    config["sources"]["buy"] = PriceSource(
        "forecast",
        (
            IntervalBinding(
                EntityBinding("sensor.market", attribute="rows"),
                start_path="start",
                interval_minutes=60,
                value_path="price",
                unit="EUR/kWh",
                value_kind="price",
            ),
        ),
    ).to_dict()
    if dump is None:
        config["settings"].pop("snapshot_dump", None)  # an installation from 0.1.49
    else:
        config["settings"]["snapshot_dump"] = dump
    return config


class Run:
    """What one entry computed: the compute() results and the engine-seam calls."""

    def __init__(self):
        self.results = []  # compute() return values, in order
        self.errors = []  # exceptions compute() raised
        self.solves = []  # (given Problem, kwargs, Plan, solved Problem)
        self.analyses = []  # (CompassSettings, ConsumptionAnalysis)

    def reset(self):
        for items in (self.results, self.errors, self.solves, self.analyses):
            items.clear()


def _spy(monkeypatch):
    run = Run()
    real_compute = coordinator_module.compute
    real_solve = runtime_module.solve_released
    real_analyze = runtime_module.analyze_consumption

    def compute(*args, **kwargs):
        try:
            result = real_compute(*args, **kwargs)
        except BaseException as err:
            run.errors.append(err)
            raise
        run.results.append(result)
        return result

    def solve_released(problem, **kwargs):
        plan, solved = real_solve(problem, **kwargs)
        run.solves.append((problem, kwargs, plan, solved))
        return plan, solved

    def analyze_consumption(problem, plan, *, settings, **kwargs):
        analysis = real_analyze(problem, plan, settings=settings, **kwargs)
        run.analyses.append((settings, analysis))
        return analysis

    monkeypatch.setattr(coordinator_module, "compute", compute)
    monkeypatch.setattr(runtime_module, "solve_released", solve_released)
    monkeypatch.setattr(runtime_module, "analyze_consumption", analyze_consumption)
    return run


def _site(hass, tmp_path, freezer):
    """HA config dir in tmp_path; an owner's home with coordinates, URLs, a token."""
    freezer.move_to(NOW)
    hass.config.config_dir = str(tmp_path)
    hass.config.latitude = LAT
    hass.config.longitude = LON
    hass.config.internal_url = f"http://{IP_INTERNAL}:8123"
    hass.states.async_set("input_number.limit", "5", {"unit_of_measurement": "kW"})
    now = dt_util.utcnow()
    hass.states.async_set(
        "sensor.market",
        "ok",
        {
            "friendly_name": "Market SECRET-NAME",
            "access_token": TOKEN,
            "host": IP_STATE,
            "rows": [
                {"start": now + timedelta(hours=index), "price": price}
                for index, price in enumerate((0, 0.1, 0.5, 1.5))
            ],
        },
    )


async def _start(hass, tmp_path, freezer, monkeypatch, dump):
    """Set the entry up, drop whatever the setup solve wrote, return (entry, run)."""
    _site(hass, tmp_path, freezer)
    run = _spy(monkeypatch)
    entry = MockConfigEntry(
        domain="energy_compass", data=_config(dump), title="Refresh", version=2
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert run.results, "the setup solve never ran"
    shutil.rmtree(tmp_path / DIRNAME, ignore_errors=True)
    run.reset()
    return entry, run


async def _recalculate(hass, entry, freezer, minutes=10):
    """One fresh compute at a new UTC second."""
    freezer.tick(timedelta(minutes=minutes))
    await entry.runtime_data.async_recalculate()
    await hass.async_block_till_done()


def _files(tmp_path):
    folder = tmp_path / DIRNAME
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _iso(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(type(value))


def _plain(obj):
    """dataclasses -> JSON-shaped, datetimes -> UTC ISO strings (both sides compared)."""
    data = json.loads(json.dumps(obj, default=_iso))
    return _utc(data)


_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)$")


def _utc(value):
    if isinstance(value, dict):
        return {key: _utc(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_utc(item) for item in value]
    if isinstance(value, str) and _STAMP.match(value):
        return datetime.fromisoformat(value).astimezone(UTC).isoformat()
    return value


def _same(actual, expected, path="$"):
    """Equal JSON-shaped values; floats to 1e-12 relative (JSON round-trips repr exactly)."""
    if isinstance(expected, bool) or expected is None or isinstance(expected, str):
        assert actual == expected, f"{path}: expected {expected!r} got {actual!r}"
    elif isinstance(expected, (int, float)):
        assert isinstance(actual, (int, float)) and not isinstance(actual, bool), (
            f"{path}: expected number {expected!r} got {actual!r}"
        )
        assert actual == pytest.approx(expected, rel=1e-12, abs=1e-12), (
            f"{path}: expected {expected!r} got {actual!r}"
        )
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), (
            f"{path}: expected {len(expected)} items got "
            f"{len(actual) if isinstance(actual, list) else actual!r}"
        )
        for index, (a, e) in enumerate(zip(actual, expected, strict=True)):
            _same(a, e, f"{path}[{index}]")
    else:
        assert isinstance(actual, dict), f"{path}: expected an object got {actual!r}"
        assert set(actual) == set(expected), (
            f"{path}: keys differ: {sorted(set(actual) ^ set(expected))}"
        )
        for key in expected:
            _same(actual[key], expected[key], f"{path}.{key}")


# Wall-clock bits of compute()'s result that differ run to run on the same input.
def _stable(result):
    text = json.dumps(result, default=_iso, sort_keys=True)
    data = json.loads(text)
    return _scrub(data)


def _scrub(value):
    if isinstance(value, dict):
        return {
            key: _scrub(item)
            for key, item in value.items()
            if not re.search(r"elapsed|duration|solve_time|_seconds$|_ms$", key)
        }
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _validator():
    resources = {}
    for path in SCHEMAS.glob("*.v1.schema.json"):
        schema = json.loads(path.read_text())
        resources[schema["$id"]] = Resource.from_contents(schema)
    registry = Registry().with_resources(resources.items())
    snapshot = json.loads((SCHEMAS / "snapshot.v1.schema.json").read_text())
    return Draft202012Validator(snapshot, registry=registry)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _warnings(caplog):
    return [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name.startswith("custom_components.energy_compass")
        and "snapshot" in record.getMessage().lower()
    ]


# ------------------------------------------------------------------ c1: off


@pytest.mark.parametrize("dump", [False, None], ids=["explicit_off", "absent"])
async def test_s003_c1_option_off_writes_no_file_or_directory(
    recorder_mock,
    hass,
    enable_custom_integrations,
    freezer,
    monkeypatch,
    tmp_path,
    dump,
):
    entry, run = await _start(hass, tmp_path, freezer, monkeypatch, dump)
    await _recalculate(hass, entry, freezer)
    await _recalculate(hass, entry, freezer)

    assert len(run.results) == 2  # the planner really ran, twice
    assert not (tmp_path / DIRNAME).exists()
    assert not any("snapshot" in p.name for p in tmp_path.rglob("*"))
    assert await hass.config_entries.async_unload(entry.entry_id)


def test_s003_c1_the_option_is_off_by_default():
    assert "snapshot_dump" in BOOLEANS, "no boolean setting `snapshot_dump`"
    assert BOOLEANS["snapshot_dump"][1] is False
    settings = default_configuration("EUR", "UTC")["settings"]
    assert settings["snapshot_dump"] is False


async def test_s003_c1_option_on_and_off_give_equal_results(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch, tmp_path
):
    """Same input at the same instant: same plan, MC(t), levels, same compute() result."""
    outcomes = {}
    for dump in (False, True):
        entry, run = await _start(hass, tmp_path, freezer, monkeypatch, dump)
        await _recalculate(hass, entry, freezer)
        assert len(run.results) == 1 and not run.errors
        (_given, _kwargs, plan, solved), (_, analysis) = run.solves[0], run.analyses[0]
        outcomes[dump] = {
            "result": _stable(run.results[0]),
            "plan": _plain(asdict(plan)),
            "solved": _plain(asdict(solved)),
            "opportunities": _plain([asdict(o) for o in analysis.opportunities]),
            "published": entry.runtime_data.data["status"],
        }
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()
        freezer.move_to(NOW)

    assert outcomes[True]["published"] == outcomes[False]["published"]
    for part in ("plan", "solved", "opportunities", "result"):
        _same(outcomes[True][part], outcomes[False][part], part)
    assert type(outcomes[True]["result"]) is type(outcomes[False]["result"])
    assert len(_files(tmp_path)) == 1  # ... and the "on" run did dump


# ------------------------------------------------------------------ c2: on


async def test_s003_c2_one_valid_file_per_compute(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch, tmp_path
):
    entry, run = await _start(hass, tmp_path, freezer, monkeypatch, True)

    await _recalculate(hass, entry, freezer)
    assert len(run.results) == 1
    first = _files(tmp_path)
    assert len(first) == 1
    assert FILENAME.match(first[0].name), first[0].name

    await _recalculate(hass, entry, freezer)
    assert len(run.results) == 2
    files = _files(tmp_path)
    assert len(files) == 2, [f.name for f in files]
    assert all(FILENAME.match(f.name) for f in files)
    assert len({f.name for f in files}) == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_s003_c2_file_is_a_valid_snapshot_v1(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch, tmp_path
):
    entry, _run = await _start(hass, tmp_path, freezer, monkeypatch, True)
    await _recalculate(hass, entry, freezer)
    (path,) = _files(tmp_path)
    snapshot = _read(path)

    errors = sorted(_validator().iter_errors(snapshot), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors[:5]]

    assert snapshot["schema_version"] == 1
    captured = datetime.fromisoformat(snapshot["captured_at"])
    assert captured.tzinfo is not None, "captured_at needs an offset"
    assert abs((captured - dt_util.utcnow()).total_seconds()) < 60
    stamp = datetime.strptime(path.stem, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    assert abs((stamp - captured).total_seconds()) <= 2, (
        "file name is the UTC capture time"
    )

    source = snapshot["source"]
    assert source["integration"] == "ha-energy-compass"
    assert source["version"] == VERSION
    assert source["python"] == platform.python_version()
    assert source["machine"] == platform.machine()
    import scipy

    assert source["scipy"] == scipy.__version__

    assert snapshot["expected"]["core_version"] == f"ha-{VERSION}"
    assert 0 <= snapshot["elapsed_s"] < 120
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_s003_c2_request_reproduces_what_solve_released_got(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch, tmp_path
):
    entry, run = await _start(hass, tmp_path, freezer, monkeypatch, True)
    await _recalculate(hass, entry, freezer)
    (path,) = _files(tmp_path)
    request = _read(path)["request"]
    (given, kwargs, _plan, _solved), (compass, _analysis) = (
        run.solves[0],
        run.analyses[0],
    )

    assert request["schema_version"] == 1
    # The Problem as handed to solve_released, before any rung of the ladder.
    _same(request["problem"], _plain(asdict(given)), "request.problem")
    assert len(request["problem"]["slots"]) == len(given.slots) > 0
    assert request["problem"]["site"]["grid_import_kw"] == 5  # the helper's value
    assert request["problem"]["timezone"] == "UTC"
    # CompassSettings and the solver budgets the run used.
    _same(request["compass"], _plain(asdict(compass)), "request.compass")
    solver = request["solver"]
    assert solver["total_time_limit_s"] == pytest.approx(kwargs["budget_s"])
    assert min(solver["solve_time_limit_s"], solver["total_time_limit_s"]) == (
        pytest.approx(kwargs["time_limit_s"])
    )
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_s003_c2_expected_is_what_the_engine_returned(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch, tmp_path
):
    entry, run = await _start(hass, tmp_path, freezer, monkeypatch, True)
    await _recalculate(hass, entry, freezer)
    (path,) = _files(tmp_path)
    expected = _read(path)["expected"]
    (given, _kwargs, plan, solved), (_, analysis) = run.solves[0], run.analyses[0]

    plan_fields = _plain(asdict(plan))
    flows = plan_fields.pop("flows")
    _same(expected["plan"], plan_fields, "expected.plan")

    assert len(expected["slots"]) == len(solved.slots) == len(flows)
    for index, (row, slot, flow) in enumerate(
        zip(expected["slots"], solved.slots, flows)
    ):
        _same(
            row,
            {**_plain({"start": slot.start, "end": slot.end}), "flow": flow},
            f"expected.slots[{index}]",
        )

    wanted = [
        {
            "start": item.start,
            "end": item.end,
            "mc_per_kwh": item.cost_per_kwh,
            "level": item.level,
        }
        for item in analysis.opportunities
    ]
    assert wanted, "the scenario must produce MC(t) rows"
    _same(expected["opportunities"], _plain(wanted), "expected.opportunities")
    assert any(row["level"] for row in expected["opportunities"])

    if solved == given:
        assert expected["rung"] == "as_is"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_s003_c2_written_through_a_temp_file_and_rename(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch, tmp_path
):
    entry, run = await _start(hass, tmp_path, freezer, monkeypatch, True)

    # Success: the folder holds only finished files (no .tmp, no hidden leftovers).
    await _recalculate(hass, entry, freezer)
    names = [p.name for p in (tmp_path / DIRNAME).iterdir()]
    assert len(names) == 1 and FILENAME.match(names[0]), names
    _read(tmp_path / DIRNAME / names[0])  # parses: never a partial document

    # The final name can only appear through a rename: when every rename fails, no file
    # under a final name exists, so a reader can never see half a document.
    def no_rename(*args, **kwargs):
        raise OSError("rename refused")

    for target in (
        (os, "replace"),
        (os, "rename"),
        (shutil, "move"),
        (pathlib.Path, "replace"),
        (pathlib.Path, "rename"),
    ):
        monkeypatch.setattr(*target, no_rename)
    await _recalculate(hass, entry, freezer)
    finals = [p for p in (tmp_path / DIRNAME).iterdir() if FILENAME.match(p.name)]
    assert len(finals) == 1, "a second final-named file appeared without a rename"
    assert len(run.results) == 2 and not run.errors
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ c3: privacy


def _numbers_named_lat_lon(value, found):
    if isinstance(value, dict):
        for key, item in value.items():
            if re.fullmatch(r"(?i)lat|lon|lng|latitude|longitude", key) and isinstance(
                item, (int, float)
            ):
                found.append((key, item))
            _numbers_named_lat_lon(item, found)
    elif isinstance(value, list):
        for item in value:
            _numbers_named_lat_lon(item, found)


_HA_DOMAIN = (
    r"sensor|binary_sensor|input_number|input_boolean|input_select|input_datetime|"
    r"input_text|number|select|switch|sun|weather|person|zone|notify|automation|script|"
    r"climate|light|button|device_tracker|update|group|template"
)


async def test_s003_c3_dump_has_no_entity_ids_tokens_ips_or_precise_coordinates(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch, tmp_path
):
    entry, _run = await _start(hass, tmp_path, freezer, monkeypatch, True)
    await _recalculate(hass, entry, freezer)
    (path,) = _files(tmp_path)
    text = path.read_text(encoding="utf-8")
    snapshot = json.loads(text)
    assert "request" in snapshot and "expected" in snapshot  # not an empty stub

    for planted in (*ENTITIES, "SECRET-NAME", TOKEN, IP_INTERNAL, IP_STATE, "8123"):
        assert planted not in text, f"{planted!r} leaked into the dump"
    # The entity ids of this very test config, whatever their domain.
    for entity_id in hass.states.async_entity_ids():
        assert entity_id not in text, f"entity id {entity_id} leaked"
    assert not re.search(rf"\b(?:{_HA_DOMAIN})\.[a-z0-9_]+", text), "entity id pattern"
    assert not re.search(
        r"\b[a-z][a-z0-9_]*\.[a-z0-9_]*[a-z_][a-z0-9_]*\b",
        text.replace("ha-energy-compass", ""),
    ), "domain.object_id pattern"
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text), "IPv4 address"
    assert not re.search(r"(?i)token|password|secret|bearer", text), "credential word"

    for literal in (str(LAT), str(LON), "52.2296", "21.0122", "52.23", "21.01"):
        assert literal not in text, f"home coordinate {literal} leaked"
    found = []
    _numbers_named_lat_lon(snapshot, found)
    for key, number in found:
        assert round(number, 2) == number, f"{key}={number} has more than 2 decimals"
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ failure mode


@pytest.mark.parametrize("failure", ["folder_is_a_file", "rename_fails"])
async def test_s003_dump_write_failure_is_a_warning_and_the_plan_is_unaffected(
    recorder_mock,
    hass,
    enable_custom_integrations,
    freezer,
    monkeypatch,
    tmp_path,
    caplog,
    failure,
):
    # Reference: the same instant with the option off.
    entry, run = await _start(hass, tmp_path, freezer, monkeypatch, False)
    await _recalculate(hass, entry, freezer)
    reference = _stable(run.results[0])
    status = entry.runtime_data.data["status"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    freezer.move_to(NOW)

    entry, run = await _start(hass, tmp_path, freezer, monkeypatch, True)
    if failure == "folder_is_a_file":
        (tmp_path / DIRNAME).write_text("not a directory")  # works even as root
    else:

        def refuse(*args, **kwargs):
            raise OSError("disk full")

        for target in (
            (os, "replace"),
            (os, "rename"),
            (shutil, "move"),
            (pathlib.Path, "replace"),
            (pathlib.Path, "rename"),
        ):
            monkeypatch.setattr(*target, refuse)

    with caplog.at_level(logging.WARNING):
        await _recalculate(hass, entry, freezer)

    assert not run.errors, run.errors
    assert len(run.results) == 1
    _same(_stable(run.results[0]), reference, "result")
    assert type(run.results[0]) is type(reference) or isinstance(run.results[0], dict)
    assert entry.runtime_data.data["status"] == status
    assert _warnings(caplog), "no WARNING naming the snapshot dump"
    assert not [
        r
        for r in caplog.records
        if r.levelno >= logging.ERROR and r.name.startswith("custom_components")
    ], "a dump failure must not be an ERROR"
    assert not [p for p in tmp_path.rglob("*.json") if FILENAME.match(p.name)]
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ options flow


_SKIP = {"preview", "menu", "show_expert", "hide_expert"}


async def _find_form(hass, entry, key):
    """Walk the options flow like the owner does; return the form that offers `key`."""

    async def open_path(path):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "show_expert"}
        )
        for step in path:
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {"next_step_id": step}
            )
        return result

    root = await open_path(())
    queue = [(step,) for step in root["menu_options"] if step not in _SKIP]
    while queue:
        path = queue.pop(0)
        result = await open_path(path)
        if result["type"] == "menu":
            queue += [(*path, s) for s in result["menu_options"] if s not in _SKIP]
        elif result["type"] == "form" and key in {
            str(k) for k in result["data_schema"].schema
        }:
            return path, result
    return None, None


async def test_s003_options_flow_offers_a_boolean_default_off(
    recorder_mock, hass, enable_custom_integrations
):
    import voluptuous as vol

    entry = MockConfigEntry(
        domain="energy_compass", data=_config(None), title="Refresh", version=2
    )
    entry.add_to_hass(hass)
    _path, form = await _find_form(hass, entry, "snapshot_dump")
    assert form is not None, "no options-flow step offers `snapshot_dump`"
    marker = next(k for k in form["data_schema"].schema if str(k) == "snapshot_dump")
    assert isinstance(marker, vol.Optional | vol.Required)
    assert marker.default() is False  # off for an installation that never set it
    validator = form["data_schema"].schema[marker]
    assert type(validator).__name__ == "BooleanSelector" or validator is bool


_STRINGS = [
    COMPONENT / "strings.json",
    COMPONENT / "translations" / "en.json",
    COMPONENT / "translations" / "pl.json",
]


def _data_labels(document):
    """Labels `options.step.<step>.data.snapshot_dump` (and data_description) found."""
    labels, descriptions = [], []
    for step in document["options"]["step"].values():
        if "snapshot_dump" in step.get("data", {}):
            labels.append(step["data"]["snapshot_dump"])
        if "snapshot_dump" in step.get("data_description", {}):
            descriptions.append(step["data_description"]["snapshot_dump"])
    return labels, descriptions


@pytest.mark.parametrize("path", _STRINGS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_s003_options_flow_strings_exist_in_english_and_polish(path):
    labels, descriptions = _data_labels(json.loads(path.read_text(encoding="utf-8")))
    assert labels and all(label.strip() for label in labels), "no label"
    assert descriptions and all(text.strip() for text in descriptions), "no description"


def test_s003_polish_strings_are_translated_not_copied():
    english, _ = _data_labels(json.loads(_STRINGS[1].read_text(encoding="utf-8")))
    polish, _ = _data_labels(json.loads(_STRINGS[2].read_text(encoding="utf-8")))
    assert english and polish and polish != english
    assert json.loads(_STRINGS[0].read_text(encoding="utf-8")) == json.loads(
        _STRINGS[1].read_text(encoding="utf-8")
    ), "strings.json and translations/en.json must stay equal"
