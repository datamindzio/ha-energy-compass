import json
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.energy_compass import config_flow
from custom_components.energy_compass.engine.models import InputError
from custom_components.energy_compass.presets import PRESETS
from custom_components.energy_compass.runtime import build_problem
from custom_components.energy_compass.settings import (
    default_configuration,
    merged_configuration,
)
from custom_components.energy_compass.source_management import (
    selected_source,
    source_inventory,
)
from custom_components.energy_compass.sources.tariffs import CATALOG, TariffSchedule

# Prefill expectations here are 2026 literals; see `snapshot_2026` in conftest.py.
pytestmark = pytest.mark.usefixtures("snapshot_2026")

NOW = "2026-09-18T10:00:00+00:00"
COMPONENT_DIR = (
    Path(__file__).resolve().parent.parent / "custom_components" / "energy_compass"
)
RCE_RECORDS = [
    {"dtime": "2026-09-18 11:00:00", "rce_pln": 400.0, "period": "10:45 - 11:00"},
    {"dtime": "2026-09-18 11:15:00", "rce_pln": 420.0, "period": "11:00 - 11:15"},
]
SCHEDULE_PGE = {"tariff": "pge_g12", "meter_winter_clock": False, "params": {}}


def pln_config():
    config = default_configuration("PLN", "Europe/Warsaw")
    config["settings"].update(
        horizon_hours=2, display_horizon_hours=2, reference_horizon_hours=2
    )
    return config


async def start(hass, config):
    entry = MockConfigEntry(domain="energy_compass", data=config, version=3)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return entry, result["flow_id"]


async def configure(hass, fid, data):
    return await hass.config_entries.options.async_configure(fid, data)


def draft(hass, fid):
    return hass.config_entries.options._progress[fid]._draft


async def to_tariff(hass, fid, role):
    await configure(hass, fid, {"next_step_id": "tariffs"})
    return await configure(hass, fid, {"next_step_id": f"tariff_{role}"})


def mode_values(result):
    for marker, field in result["data_schema"].schema.items():
        if str(marker) == "mode":
            return [option["value"] for option in field.config["options"]]
    raise AssertionError("no mode field")


def default_of(result, name):
    return result["data_schema"]({})[name]


async def skip_offer(hass, fid, result):
    """Answer the operator and offer steps of the prefill flow with `manual`."""
    if result["step_id"] == "tariff_operator":
        result = await configure(
            hass, fid, {"operator": default_of(result, "operator")}
        )
    if result["step_id"] == "tariff_offer":
        result = await configure(hass, fid, {"offer": "manual"})
    return result


async def save_schedule(hass, fid, tariff="pge_g12", winter=False):
    await to_tariff(hass, fid, "buy")
    result = await configure(hass, fid, {"mode": "schedule"})
    assert result["step_id"] == "tariff_schedule"
    result = await configure(
        hass, fid, {"tariff": tariff, "meter_winter_clock": winter}
    )
    return await skip_offer(hass, fid, result)


async def save_rce(hass, fid, entity="sensor.rce"):
    await to_tariff(hass, fid, "sell")
    result = await configure(hass, fid, {"mode": "rce"})
    assert result["step_id"] == "tariff_rce"
    return await configure(hass, fid, {"entity": entity})


@pytest.fixture
def rce_state(hass):
    hass.states.async_set("sensor.rce", "400", {"prices": RCE_RECORDS})


async def test_pln_offers_schedule_and_rce_everywhere(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    buy = await to_tariff(hass, fid, "buy")
    # A buy source without zones of its own may take the distributor's zones.
    assert mode_values(buy) == [
        "fixed",
        "entity",
        "forecast",
        "schedule",
        "distribution",
        "back",
    ]
    await configure(hass, fid, {"mode": "back"})
    sell = await configure(hass, fid, {"next_step_id": "tariff_sell"})
    assert mode_values(sell) == ["fixed", "entity", "forecast", "rce", "back"]
    await configure(hass, fid, {"mode": "back"})
    await configure(hass, fid, {"next_step_id": "menu"})
    await configure(hass, fid, {"next_step_id": "sources"})
    await configure(hass, fid, {"next_step_id": "source_add"})
    result = await configure(hass, fid, {"target": "buy"})
    assert result["step_id"] == "source_mode"
    assert "schedule" in mode_values(result)
    assert "rce" not in mode_values(result)


async def test_eur_offers_neither(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, default_configuration("EUR", "UTC"))
    buy = await to_tariff(hass, fid, "buy")
    assert mode_values(buy) == ["fixed", "entity", "forecast", "back"]
    await configure(hass, fid, {"mode": "back"})
    sell = await configure(hass, fid, {"next_step_id": "tariff_sell"})
    assert mode_values(sell) == ["fixed", "entity", "forecast", "back"]
    with pytest.raises(InvalidData):
        await configure(hass, fid, {"mode": "rce"})


async def test_schedule_save_follows_the_key_hygiene_row(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    entry, fid = await start(hass, config)
    result = await save_schedule(hass, fid)
    assert result["step_id"] == "tariffs"
    buy = draft(hass, fid)["sources"]["buy"]
    assert buy["mode"] == "schedule"
    assert buy["forecast"] == []
    assert buy["fixed"] is None
    assert buy["schedule"] == SCHEDULE_PGE
    assert "floor_per_kwh" not in buy
    assert buy["multiplier"] == config["sources"]["buy"]["multiplier"]
    assert dict(entry.data) == config


async def test_enea_schedule_routes_through_hours_and_stores_ints(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    result = await save_schedule(hass, fid, "enea_g12", winter=True)
    assert result["step_id"] == "tariff_schedule_hours"
    assert default_of(result, "night_start") == "22"
    assert default_of(result, "afternoon_start") == "13"
    result = await configure(hass, fid, {"night_start": "23", "afternoon_start": "15"})
    assert result["step_id"] == "tariff_offer"
    result = await skip_offer(hass, fid, result)
    assert result["step_id"] == "tariffs"
    assert draft(hass, fid)["sources"]["buy"]["schedule"] == {
        "tariff": "enea_g12",
        "meter_winter_clock": True,
        "params": {"night_start": 23, "afternoon_start": 15},
    }
    buy = await configure(hass, fid, {"next_step_id": "tariff_buy"})
    assert default_of(buy, "mode") == "schedule"
    form = await configure(hass, fid, {"mode": "schedule"})
    assert default_of(form, "tariff") == "enea_g12"
    assert default_of(form, "meter_winter_clock") is True
    hours = await configure(
        hass, fid, {"tariff": "enea_g12", "meter_winter_clock": True}
    )
    assert default_of(hours, "night_start") == "23"
    assert default_of(hours, "afternoon_start") == "15"


async def test_changing_tariff_resets_enea_hours_to_the_catalog_default(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["sources"]["buy"].update(
        mode="schedule",
        schedule={
            "tariff": "pge_g12",
            "meter_winter_clock": False,
            "params": {},
        },
    )
    _, fid = await start(hass, config)
    result = await save_schedule(hass, fid, "enea_g12")
    assert default_of(result, "night_start") == "22"


async def test_rce_save_builds_the_pse_binding_with_a_zero_floor(
    recorder_mock, hass, enable_custom_integrations, freezer, rce_state
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    result = await save_rce(hass, fid)
    assert result["step_id"] == "tariffs"
    sell = draft(hass, fid)["sources"]["sell"]
    preset = PRESETS["pse"]
    assert sell["mode"] == "forecast"
    assert sell["floor_per_kwh"] == 0.0
    assert sell["fixed"] is None
    assert "schedule" not in sell
    binding = sell["forecast"][0]
    assert binding["entity"]["entity_id"] == "sensor.rce"
    assert binding["entity"]["attribute"] == preset.price_attribute == "prices"
    assert binding["value_path"] == preset.price_value_field
    assert binding["end_path"] == preset.price_end_field
    assert binding["start_path"] is None
    assert binding["unit"] == "PLN/MWh"
    assert binding["interval_minutes"] == 15
    assert binding["value_kind"] == "price"
    assert binding["value_sign"] == 1
    assert binding["source_timezone"] == "Europe/Warsaw"
    assert binding["max_age_seconds"] == 24 * 3600


async def test_rce_entity_without_prices_re_shows_the_form(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    hass.states.async_set("sensor.plain", "1", {})
    _, fid = await start(hass, pln_config())
    result = await save_rce(hass, fid, "sensor.plain")
    assert result["step_id"] == "tariff_rce"
    assert result["errors"] == {"base": "invalid_source"}
    assert draft(hass, fid)["sources"]["sell"]["mode"] == "fixed"


async def test_schedule_to_fixed_drops_the_schedule(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    await save_schedule(hass, fid)
    await configure(hass, fid, {"next_step_id": "tariff_buy"})
    result = await configure(hass, fid, {"mode": "fixed"})
    assert result["step_id"] == "tariffs"
    buy = draft(hass, fid)["sources"]["buy"]
    assert buy["mode"] == "fixed"
    assert "schedule" not in buy


async def test_rce_to_fixed_drops_the_floor(
    recorder_mock, hass, enable_custom_integrations, freezer, rce_state
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    await save_rce(hass, fid)
    await configure(hass, fid, {"next_step_id": "tariff_sell"})
    result = await configure(hass, fid, {"mode": "fixed"})
    assert result["step_id"] == "tariffs"
    sell = draft(hass, fid)["sources"]["sell"]
    assert sell["mode"] == "fixed"
    assert "floor_per_kwh" not in sell
    assert sell["forecast"] == []


async def test_rce_to_generic_forecast_edit_keeps_the_floor(
    recorder_mock, hass, enable_custom_integrations, freezer, rce_state
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    await save_rce(hass, fid)
    await configure(hass, fid, {"next_step_id": "tariff_sell"})
    result = await configure(hass, fid, {"mode": "forecast"})
    assert result["step_id"] == "source_entity"
    result = await configure(hass, fid, {"entity_id": "sensor.rce"})
    assert result["step_id"] == "source_attribute"
    result = await configure(hass, fid, {"attribute": "prices"})
    assert result["step_id"] == "source_mapping"
    result = await configure(hass, fid, result["data_schema"]({}))
    assert result["step_id"] == "tariffs", result.get("errors")
    sell = draft(hass, fid)["sources"]["sell"]
    assert sell["mode"] == "forecast"
    assert sell["floor_per_kwh"] == 0.0


async def test_helper_bound_fixed_to_schedule_drops_only_the_rate_helper(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    helper = {
        "entity": {"entity_id": "sensor.rate"},
        "unit": "PLN/kWh",
        "source_unit": "PLN/kWh",
        "multiplier": 1,
        "max_age_seconds": None,
    }
    config["helpers"] = {"buy_rate": helper, "buy_off_peak_rate": helper}
    _, fid = await start(hass, config)
    await save_schedule(hass, fid)
    helpers = draft(hass, fid)["helpers"]
    assert "buy_rate" not in helpers
    assert helpers["buy_off_peak_rate"] == helper


async def test_schedule_to_schedule_keeps_both_rate_helpers(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    helper = {
        "entity": {"entity_id": "sensor.rate"},
        "unit": "PLN/kWh",
        "source_unit": "PLN/kWh",
        "multiplier": 1,
        "max_age_seconds": None,
    }
    config["sources"]["buy"].update(mode="schedule", fixed=None, schedule=SCHEDULE_PGE)
    config["helpers"] = {"buy_rate": helper, "buy_off_peak_rate": helper}
    _, fid = await start(hass, config)
    await save_schedule(hass, fid, "tauron_g12")
    helpers = draft(hass, fid)["helpers"]
    assert helpers == {"buy_rate": helper, "buy_off_peak_rate": helper}
    assert draft(hass, fid)["sources"]["buy"]["schedule"]["tariff"] == "tauron_g12"


async def test_reverse_mapping_defaults_and_inventory_label(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["sources"]["buy"].update(mode="schedule", fixed=None, schedule=SCHEDULE_PGE)
    config["sources"]["sell"].update(
        mode="forecast",
        fixed=None,
        floor_per_kwh=0.0,
        forecast=[
            {
                "entity": {"entity_id": "sensor.rce", "attribute": "prices"},
                "value_path": "rce_pln",
                "end_path": "dtime",
                "interval_minutes": 15,
                "unit": "PLN/MWh",
                "value_kind": "price",
            }
        ],
    )
    _, fid = await start(hass, config)
    buy = await to_tariff(hass, fid, "buy")
    assert default_of(buy, "mode") == "schedule"
    await configure(hass, fid, {"mode": "back"})
    sell = await configure(hass, fid, {"next_step_id": "tariff_sell"})
    assert default_of(sell, "mode") == "rce"
    en = dict(source_inventory(config, None, "en"))
    labels = {ref.role: label for ref, label in en.items()}
    assert labels["buy"] == (
        "Buy · Polish tariff schedule (G11/G12/G12w/G12r/G13) · PGE Dystrybucja G12"
    )
    pl = {ref.role: label for ref, label in source_inventory(config, None, "pl")}
    assert (
        pl["buy"] == "Zakup · Taryfa OSD (G11/G12/G12w/G12r/G13) · PGE Dystrybucja G12"
    )


async def test_source_edit_on_schedule_buy_opens_the_schedule_step(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["sources"]["buy"].update(mode="schedule", fixed=None, schedule=SCHEDULE_PGE)
    _, fid = await start(hass, config)
    await configure(hass, fid, {"next_step_id": "sources"})
    inventory = await configure(hass, fid, {"next_step_id": "source_inventory"})
    options = inventory["data_schema"].schema
    selector_field = next(v for k, v in options.items() if str(k) == "source")
    index = next(
        o["value"]
        for o in selector_field.config["options"]
        if o["label"].startswith("Buy")
    )
    await configure(hass, fid, {"source": index})
    result = await configure(hass, fid, {"next_step_id": "source_edit"})
    assert result["step_id"] == "tariff_schedule"
    assert default_of(result, "tariff") == "pge_g12"


async def test_untouched_legacy_entry_round_trips_sources_byte_identically(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    entry = MockConfigEntry(domain="energy_compass", data=config, version=3)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    fid = result["flow_id"]
    await configure(hass, fid, {"next_step_id": "preview"})
    result = await configure(hass, fid, {"confirm": True})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done(wait_background_tasks=True)
    saved = result["data"]["configuration"]["sources"]
    assert json.dumps(saved, sort_keys=True) == json.dumps(
        config["sources"], sort_keys=True
    )
    assert merged_configuration(entry)["sources"] == config["sources"]
    assert await hass.config_entries.async_unload(entry.entry_id)


def _walk(doc, path):
    node = doc
    for part in path:
        node = node[part]
    return node


STEP_KEYS = {
    "tariff_schedule": ("title", ("data", "tariff"), ("data", "meter_winter_clock")),
    "tariff_schedule_hours": (
        "title",
        ("data", "night_start"),
        ("data", "afternoon_start"),
    ),
    "tariff_operator": ("title", ("data", "operator"), "description"),
    "tariff_offer": ("title", ("data", "offer"), "description"),
    "tariff_charges": (
        "title",
        ("data", "phases"),
        ("data", "billing_months"),
        ("data", "consumption_max_kwh"),
        "description",
    ),
    "tariff_rce": ("title", ("data", "entity"), "description"),
    "tariff_distribution": (
        "title",
        ("data", "tariff"),
        ("data", "meter_winter_clock"),
    ),
    "tariff_distribution_hours": (
        "title",
        ("data", "night_start"),
        ("data", "afternoon_start"),
    ),
}


@pytest.mark.parametrize(
    "file", ["strings.json", "translations/en.json", "translations/pl.json"]
)
def test_new_steps_and_rate_labels_exist_in_every_translation_file(file):
    doc = json.loads((COMPONENT_DIR / file).read_text())
    for section in ("config", "options"):
        for step, keys in STEP_KEYS.items():
            for key in keys:
                path = (
                    section,
                    "step",
                    step,
                    *(key if isinstance(key, tuple) else (key,)),
                )
                assert _walk(doc, path)
        data = doc[section]["step"]["tariff_values"]["data"]
        english = file != "translations/pl.json"
        assert data["buy_rate"] == (
            "Buy rate (fixed, or G11/peak rate of a tariff schedule)"
            if english
            else "Cena zakupu (stała albo G11/szczytowa w taryfie OSD)"
        )
        for key in (
            "buy_distribution_mode",
            "buy_distribution_rate",
            "buy_distribution_off_peak_rate",
        ):
            assert data[key]
        assert "buy_energy_rate" not in data
        assert data["buy_off_peak_rate"] == (
            "Off-peak buy rate (G12/G12w/G12r/G13 tariff schedule)"
            if english
            else "Cena zakupu poza szczytem (taryfa OSD G12/G12w/G12r/G13)"
        )
        assert data["buy_mid_peak_rate"] == (
            "Mid-peak buy rate (G13 tariffs)"
            if english
            else "Cena zakupu w strefie pośredniej (taryfa OSD G13)"
        )
        assert data["buy_distribution_mid_peak_rate"] == (
            "Mid-peak distribution rate"
            if english
            else "Stawka dystrybucji w strefie pośredniej"
        )


async def save_distribution(hass, fid, tariff="pge_g12", winter=False):
    await to_tariff(hass, fid, "buy")
    result = await configure(hass, fid, {"mode": "distribution"})
    assert result["step_id"] == "tariff_distribution"
    return await configure(hass, fid, {"tariff": tariff, "meter_winter_clock": winter})


async def test_distribution_tariff_is_stored_beside_the_buy_source(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    _, fid = await start(hass, config)
    result = await save_distribution(hass, fid)
    assert result["step_id"] == "tariffs"
    buy = draft(hass, fid)["sources"]["buy"]
    # The buy source itself is untouched; only the zones are added.
    assert buy["mode"] == config["sources"]["buy"]["mode"]
    assert buy["fixed"] == config["sources"]["buy"]["fixed"]
    assert buy["distribution_schedule"] == SCHEDULE_PGE
    assert "schedule" not in buy
    # The select defaults to the stored tariff, and "none" drops it again.
    await configure(hass, fid, {"next_step_id": "tariff_buy"})
    form = await configure(hass, fid, {"mode": "distribution"})
    assert default_of(form, "tariff") == "pge_g12"
    result = await configure(hass, fid, {"tariff": "none", "meter_winter_clock": False})
    assert result["step_id"] == "tariffs"
    assert "distribution_schedule" not in draft(hass, fid)["sources"]["buy"]


async def test_enea_distribution_routes_through_hours(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    result = await save_distribution(hass, fid, "enea_g12", winter=True)
    assert result["step_id"] == "tariff_distribution_hours"
    assert default_of(result, "night_start") == "22"
    result = await configure(hass, fid, {"night_start": "23", "afternoon_start": "15"})
    assert result["step_id"] == "tariffs"
    assert draft(hass, fid)["sources"]["buy"]["distribution_schedule"] == {
        "tariff": "enea_g12",
        "meter_winter_clock": True,
        "params": {"night_start": 23, "afternoon_start": 15},
    }


async def test_distribution_is_not_offered_with_a_schedule_source_or_in_euro(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    await save_schedule(hass, fid)
    result = await configure(hass, fid, {"next_step_id": "tariff_buy"})
    assert "distribution" not in mode_values(result)
    with pytest.raises(InvalidData):
        await configure(hass, fid, {"mode": "distribution"})
    _, fid = await start(hass, default_configuration("EUR", "UTC"))
    result = await to_tariff(hass, fid, "buy")
    assert "distribution" not in mode_values(result)
    await configure(hass, fid, {"mode": "back"})
    sell = await configure(hass, fid, {"next_step_id": "tariff_sell"})
    assert "distribution" not in mode_values(sell)


async def test_switching_the_buy_source_to_a_schedule_drops_the_distribution(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    await save_distribution(hass, fid)
    await configure(hass, fid, {"next_step_id": "tariff_buy"})
    result = await configure(hass, fid, {"mode": "schedule"})
    assert result["step_id"] == "tariff_schedule"
    offer = await configure(
        hass, fid, {"tariff": "pge_g12", "meter_winter_clock": False}
    )
    await skip_offer(hass, fid, offer)
    buy = draft(hass, fid)["sources"]["buy"]
    assert buy["schedule"] == SCHEDULE_PGE
    assert "distribution_schedule" not in buy


def _distribution_config(**settings):
    config = pln_config()
    config["sources"]["buy"]["distribution_schedule"] = dict(SCHEDULE_PGE)
    config["settings"].update(
        buy_rate=0.8,
        buy_distribution_rate=0.3,
        buy_distribution_off_peak_rate=0.1,
        **settings,
    )
    return config


def test_preview_shows_both_parts_of_the_buy_price():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    text = _preview(_distribution_config(buy_distribution_mode="added"), now)
    assert "Distribution: added on top of the buy source" in text
    assert "zones of the distribution tariff PGE Dystrybucja G12" in text
    assert "peak 0.3, off-peak 0.1 PLN/kWh" in text
    assert "VAT not applied" in text
    assert "energy part 0.8 + distribution part 0.3 = buy 1.1 PLN/kWh" in text
    included = _preview(_distribution_config(), now)
    assert "already inside the buy source price" in included
    assert "energy part 0.5 + distribution part 0.3 = buy 0.8 PLN/kWh" in included


def test_preview_is_silent_about_distribution_by_default():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    assert "Distribution" not in _preview(pln_config(), now)


def test_catalog_has_a_label_in_both_languages():
    assert all(spec.labels["en"] and spec.labels["pl"] for spec in CATALOG.values())


def _preview(config, now, role="buy"):
    problem, values, _ = build_problem(config, {}, now)
    return config_flow._price_preview(config, problem, values, role)


def _schedule_preview_config(tariff, *, winter=False, params=None, hours=12):
    config = pln_config()
    config["settings"].update(
        buy_rate=0.8,
        buy_off_peak_rate=0.4,
        horizon_hours=hours,
        display_horizon_hours=hours,
        reference_horizon_hours=hours,
    )
    schedule = TariffSchedule.default(tariff)
    config["sources"]["buy"].update(
        mode="schedule",
        fixed=None,
        schedule=TariffSchedule(
            tariff, winter, params if params is not None else schedule.params
        ).to_dict(),
    )
    return config


HINT = (
    "to verify, compare your invoice's monthly day/night kWh with your hourly "
    "import data split by these windows; if summer months are off by about one "
    "hour, enable the old-meter winter clock"
)
SUFFIX = (
    "; effective first interval {first:g} PLN/kWh; multiplier 1, addition 0 "
    "PLN/kWh, VAT not applied at 0%."
)


def test_preview_pge_g12_local_clock():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    text = _preview(_schedule_preview_config("pge_g12"), now)
    assert text == (
        "Buy source: tariff schedule PGE Dystrybucja G12; clock local time "
        "(Europe/Warsaw); off-peak today 2026-07-01 (Europe/Warsaw): "
        f"00:00–06:00, 15:00–17:00, 22:00–24:00; {HINT}; peak 0.8, off-peak "
        "0.4 PLN/kWh before multiplier" + SUFFIX.format(first=0.8)
    )


def test_preview_pge_g12_winter_clock_names_the_reference():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    text = _preview(_schedule_preview_config("pge_g12", winter=True), now)
    assert (
        "clock winter time all year (CET, UTC+1), old meter, per PGE "
        "Dystrybucja tariff 2026 §2.2.6/2.2.8/2.2.11; off-peak today "
        "2026-07-01 (Europe/Warsaw): 00:00–07:00, 16:00–18:00, 23:00–24:00;"
    ) in text


def test_preview_energa_winter_clock_has_no_reference():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    text = _preview(_schedule_preview_config("energa_g12", winter=True), now)
    assert "clock winter time all year (CET, UTC+1), old meter; off-peak" in text
    assert " per " not in text.split("off-peak today")[0]


def test_preview_enea_g12_shows_the_operator_hours():
    now = datetime(2026, 1, 14, 10, tzinfo=UTC)
    config = _schedule_preview_config(
        "enea_g12", params={"night_start": 23, "afternoon_start": 15}
    )
    text = _preview(config, now)
    assert (
        "clock local time (Europe/Warsaw); hours set by Enea Operator per meter: "
        "23:00–07:00 and 15:00–17:00 tariff time (allowed 8 h within 22–7, 2 h "
        "within 13–17), check your meter or bill; off-peak today 2026-01-14"
    ) in text


def test_preview_tauron_g12w_lists_holidays_and_all_day_windows():
    now = datetime(2026, 11, 10, 10, tzinfo=UTC)
    config = _schedule_preview_config("tauron_g12w", hours=48)
    text = _preview(config, now)
    assert "; statutory holidays in horizon: 2026-11-11; peak 0.8" in text
    holiday = _preview(config, datetime(2026, 11, 11, 10, tzinfo=UTC))
    assert "off-peak today 2026-11-11 (Europe/Warsaw): all day;" in holiday
    assert "statutory holidays in horizon: 2026-11-11;" in holiday
    quiet = _preview(config, datetime(2026, 11, 3, 10, tzinfo=UTC))
    assert "statutory holidays in horizon: none;" in quiet
    plain = _preview(_schedule_preview_config("pge_g12"), now)
    assert "statutory holidays" not in plain


def _g13_preview_config(tariff, *, hours=12):
    config = _schedule_preview_config(tariff, hours=hours)
    config["settings"].update(buy_mid_peak_rate=0.6)
    return config


def test_preview_tauron_g13_three_lines():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)  # a Wednesday
    text = _preview(_g13_preview_config("tauron_g13"), now)
    assert text == (
        "Buy source: tariff schedule Tauron Dystrybucja G13; clock local time "
        "(Europe/Warsaw); peak today 2026-07-01 (Europe/Warsaw): 19:00–22:00; "
        "mid-peak today 2026-07-01 (Europe/Warsaw): 07:00–13:00; "
        "off-peak today 2026-07-01 (Europe/Warsaw): "
        f"00:00–07:00, 13:00–19:00, 22:00–24:00; {HINT}; statutory holidays in "
        "horizon: none; peak 0.8, mid-peak 0.6, off-peak 0.4 PLN/kWh before "
        "multiplier" + SUFFIX.format(first=0.6)
    )


def test_preview_enea_g13active_saturday():
    now = datetime(2026, 7, 4, 10, tzinfo=UTC)  # a Saturday, no weekend rule
    text = _preview(_g13_preview_config("enea_g13active"), now)
    assert "tariff schedule Enea Operator G13active; " in text
    assert (
        "peak today 2026-07-04 (Europe/Warsaw): 06:00–09:00, 18:00–23:00; "
        "mid-peak today 2026-07-04 (Europe/Warsaw): 00:00–06:00, 17:00–18:00, "
        "23:00–24:00; off-peak today 2026-07-04 (Europe/Warsaw): "
        "09:00–17:00;"
    ) in text
    assert "; peak 0.8, mid-peak 0.6, off-peak 0.4 PLN/kWh before multiplier" in text
    assert "statutory holidays" not in text


def test_preview_enea_g13active_2027_free_day_lists_holidays():
    now = datetime(2027, 1, 1, 10, tzinfo=UTC)  # a Friday, holiday
    text = _preview(_g13_preview_config("enea_g13active"), now)
    assert "peak today 2027-01-01 (Europe/Warsaw): none; " in text
    assert "off-peak today 2027-01-01 (Europe/Warsaw): all day;" in text
    assert "; statutory holidays in horizon: 2027-01-01;" in text


def test_preview_enea_g13active_across_the_change_lists_holidays():
    now = datetime(2026, 12, 31, 20, tzinfo=UTC)
    text = _preview(_g13_preview_config("enea_g13active"), now)
    assert "peak today 2026-12-31 (Europe/Warsaw): 07:00–10:00, 13:00–20:00; " in text
    assert "; statutory holidays in horizon: 2027-01-01;" in text


def test_distribution_preview_three_zones():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    config = _g13_preview_config("tauron_g13")
    config["settings"].update(
        buy_distribution_mode="added",
        buy_distribution_rate=0.3,
        buy_distribution_mid_peak_rate=0.2,
        buy_distribution_off_peak_rate=0.1,
    )
    text = _preview(config, now)
    assert " Distribution: added on top of the buy source; " in text
    assert "zones of the buy tariff Tauron Dystrybucja G13; " in text
    assert "peak 0.3, mid-peak 0.2, off-peak 0.1 PLN/kWh" in text
    two = _preview(_distribution_config(buy_distribution_mode="added"), now)
    assert "peak 0.3, off-peak 0.1 PLN/kWh" in two
    assert "mid-peak" not in two


def test_source_list_g13_labels_en_pl():
    config = _g13_preview_config("tauron_g13")
    config["settings"].update(
        buy_distribution_mode="added",
        buy_distribution_rate=0.3,
        buy_distribution_mid_peak_rate=0.2,
        buy_distribution_off_peak_rate=0.1,
    )
    config["sources"]["buy"]["schedule"] = TariffSchedule.default(
        "tauron_g13"
    ).to_dict()
    en = {ref.role: label for ref, label in source_inventory(config, None, "en")}
    pl = {ref.role: label for ref, label in source_inventory(config, None, "pl")}
    assert en["buy"].startswith(
        "Buy · Polish tariff schedule (G11/G12/G12w/G12r/G13) · "
    )
    assert "peak 0.3, mid-peak 0.2, off-peak 0.1 PLN/kWh" in en["buy"]
    assert pl["buy"].startswith("Zakup · Taryfa OSD (G11/G12/G12w/G12r/G13) · ")
    assert "szczyt 0.3, strefa pośrednia 0.2, poza szczytem 0.1 PLN/kWh" in pl["buy"]


def test_preview_g11_is_a_single_rate_line():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    text = _preview(_schedule_preview_config("g11"), now)
    assert text == (
        "Buy source: tariff schedule G11 (any operator); single rate 0.8 "
        "PLN/kWh before multiplier" + SUFFIX.format(first=0.8)
    )


def test_preview_rce_line_carries_the_floor_segment():
    now = datetime(2026, 9, 18, 10, 0, tzinfo=UTC)
    config = pln_config()
    config["sources"]["sell"].update(
        mode="forecast",
        fixed=None,
        floor_per_kwh=0.0,
        forecast=[
            {
                "entity": {"entity_id": "sensor.rce", "attribute": "prices"},
                "value_path": "rce_pln",
                "end_path": "dtime",
                "interval_minutes": 15,
                "unit": "PLN/MWh",
                "value_kind": "price",
                "source_timezone": "Europe/Warsaw",
            }
        ],
    )
    states = {
        "sensor.rce": {
            "state": "1",
            "last_updated": now.isoformat(),
            "attributes": {
                "prices": [
                    {"dtime": "2026-09-18 12:15:00", "rce_pln": -50.0},
                    {"dtime": "2026-09-18 14:15:00", "rce_pln": 100.0},
                ]
            },
        }
    }
    config["settings"].update(horizon_hours=1, display_horizon_hours=1)
    config["settings"]["reference_horizon_hours"] = 1
    problem, values, _ = build_problem(config, states, now)
    text = config_flow._price_preview(config, problem, values, "sell")
    assert text.startswith(
        "Sell source: forecast sensor.rce attribute prices (value rce_pln, "
        "end path dtime; PLN/MWh); raw values floored at 0 PLN/kWh before "
        "multiplier, VAT and addition; effective first interval 0 PLN/kWh;"
    )


def test_preview_legacy_fixed_line_is_unchanged():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    config = pln_config()
    config["settings"]["buy_rate"] = 0.5
    text = _preview(config, now)
    assert text == (
        "Buy source: fixed setting; normalized 0.5 PLN/kWh; scalar rate held "
        "constant across the planning horizon; effective first interval 0.5 "
        "PLN/kWh; multiplier 1, addition 0 PLN/kWh, VAT not applied at 0%."
    )


async def test_flow_preview_renders_the_schedule_line(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to("2026-07-01T10:00:00+00:00")
    _, fid = await start(hass, _schedule_preview_config("pge_g12"))
    result = await configure(hass, fid, {"next_step_id": "preview"})
    text = result["description_placeholders"]["preview"]
    assert "Buy source: tariff schedule PGE Dystrybucja G12; clock local time" in text
    assert not result["errors"]


async def test_replacing_the_rce_source_drops_the_floor(
    recorder_mock, hass, enable_custom_integrations, freezer, rce_state
):
    freezer.move_to(NOW)
    hass.states.async_set(
        "sensor.other", "1", {"rows": [{"start": NOW, "end": NOW, "price": 1}]}
    )
    _, fid = await start(hass, pln_config())
    await save_rce(hass, fid)
    assert draft(hass, fid)["sources"]["sell"]["floor_per_kwh"] == 0.0
    flow = hass.config_entries.options._progress[fid]
    flow._source = {"target": "sell", "mode": "forecast", "operation": "replace"}
    flow._source_ref = None
    binding = flow._rce_binding("sensor.rce")
    from dataclasses import replace

    other = replace(binding, unit="PLN/kWh")
    flow._source["operation"] = "append"
    flow._save_interval(other)
    sell = draft(hass, fid)["sources"]["sell"]
    assert "floor_per_kwh" not in sell
    assert len(sell["forecast"]) == 2


async def test_appending_another_raw_rce_binding_keeps_the_floor(
    recorder_mock, hass, enable_custom_integrations, freezer, rce_state
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    await save_rce(hass, fid)
    flow = hass.config_entries.options._progress[fid]
    flow._source = {"target": "sell", "mode": "forecast", "operation": "append"}
    flow._source_ref = None
    flow._save_interval(flow._rce_binding("sensor.rce"))
    assert draft(hass, fid)["sources"]["sell"]["floor_per_kwh"] == 0.0


async def test_currency_change_is_rejected_while_a_schedule_exists(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["sources"]["buy"].update(mode="schedule", fixed=None, schedule=SCHEDULE_PGE)
    _, fid = await start(hass, config)
    await configure(hass, fid, {"next_step_id": "installation"})
    result = await configure(
        hass,
        fid,
        {
            "name": "Energy Compass",
            "currency": "EUR",
            "timezone": "Europe/Warsaw",
            "preset": "generic",
            "pv_enabled": False,
            "battery_enabled": False,
        },
    )
    assert result["step_id"] == "installation"
    assert result["errors"] == {"currency": "schedule_currency"}
    assert draft(hass, fid)["currency"] == "PLN"


@pytest.mark.parametrize(
    "file", ["strings.json", "translations/en.json", "translations/pl.json"]
)
def test_schedule_currency_error_exists_in_every_file(file):
    doc = json.loads((COMPONENT_DIR / file).read_text())
    for section in ("config", "options"):
        assert doc[section]["error"]["schedule_currency"]


HELPER = {
    "entity": {"entity_id": "sensor.rate"},
    "unit": "PLN/kWh",
    "source_unit": "PLN/kWh",
    "multiplier": 1,
    "max_age_seconds": None,
}


async def resave(flow, schedule, result=None):
    """Save again from a flow that already saved: the selection is the saved one."""
    if flow._source_ref:
        flow._source_original = selected_source(flow._draft, flow._source_ref)
    return await flow._save_schedule_source(schedule, result)


async def save_prefill(hass, fid, tariff="g11", offer="pge-ure-2026"):
    """Reach the schedule step, then hand the flow a prefill as the offer step will."""
    from custom_components.energy_compass.sources import rates

    await to_tariff(hass, fid, "buy")
    await configure(hass, fid, {"mode": "schedule"})
    flow = hass.config_entries.options._progress[fid]
    result = rates.compute_prefill(
        tariff,
        "pge",
        offer,
        phases="one_phase",
        billing_months=1,
        consumption_max_kwh=2800,
        values=flow._draft["settings"],
        helpers=flow._draft["helpers"],
    )
    return result, await resave(flow, TariffSchedule(tariff), result)


async def test_prefill_save_writes_values_and_provenance(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    result, shown = await save_prefill(hass, fid)
    assert shown["step_id"] == "tariffs"
    saved = draft(hass, fid)
    for key, value in result.values.items():
        assert saved["settings"][key] == value
    buy = saved["sources"]["buy"]
    assert buy["mode"] == "schedule"
    assert buy["schedule"]["tariff"] == "g11"
    assert buy["schedule"]["prefill"] == result.prefill.to_dict()
    assert buy["schedule"]["prefill"]["values"]["buy_rate"] == 0.5032
    assert "distribution_schedule" not in buy


async def test_prefill_save_pops_helpers_of_written_keys(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    other = {**HELPER, "entity": {"entity_id": "sensor.other"}}
    config["helpers"] = {
        "buy_rate": HELPER,
        "buy_distribution_rate": HELPER,
        "monthly_charge": HELPER,
        "daily_cycles": other,
    }
    hass.states.async_set("sensor.other", "1")
    hass.states.async_set("sensor.rate", "1")
    _, fid = await start(hass, config)
    result, _ = await save_prefill(hass, fid)
    assert set(result.unbound) == {
        "buy_rate",
        "buy_distribution_rate",
        "monthly_charge",
    }
    assert draft(hass, fid)["helpers"] == {"daily_cycles": other}


async def test_prefill_save_keeps_a_vat_helper(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["helpers"] = {"vat_percent": HELPER}
    config["settings"]["vat_percent"] = 8.0
    hass.states.async_set("sensor.rate", "8")
    _, fid = await start(hass, config)
    result, _ = await save_prefill(hass, fid)
    assert "vat_percent" not in result.values
    assert draft(hass, fid)["helpers"] == {"vat_percent": HELPER}
    assert draft(hass, fid)["settings"]["vat_percent"] == 8.0


async def test_prefill_that_the_configuration_rejects_leaves_the_draft_untouched(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    import dataclasses

    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    result, _ = await save_prefill(hass, fid)
    flow = hass.config_entries.options._progress[fid]
    before = draft(hass, fid)
    bad = dataclasses.replace(result, values={**result.values, "monthly_charge": -1.0})
    with pytest.raises(InputError, match="monthly_charge"):
        await resave(flow, TariffSchedule("g11"), bad)
    assert draft(hass, fid) is before
    assert before["settings"]["monthly_charge"] == result.values["monthly_charge"]


async def test_manual_save_drops_prefill_keeps_rates(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["helpers"] = {"buy_rate": HELPER}
    _, fid = await start(hass, config)
    result, _ = await save_prefill(hass, fid)
    assert "prefill" in draft(hass, fid)["sources"]["buy"]["schedule"]
    flow = hass.config_entries.options._progress[fid]
    await resave(flow, TariffSchedule("g11"))
    saved = draft(hass, fid)
    assert saved["sources"]["buy"]["schedule"] == {
        "tariff": "g11",
        "meter_winter_clock": False,
        "params": {},
    }
    for key, value in result.values.items():
        assert saved["settings"][key] == value
    assert "buy_rate" not in saved["helpers"]


async def test_manual_save_keeps_helpers(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["sources"]["buy"].update(mode="schedule", fixed=None, schedule=SCHEDULE_PGE)
    config["helpers"] = {"buy_rate": HELPER, "buy_distribution_rate": HELPER}
    _, fid = await start(hass, config)
    await save_schedule(hass, fid, "tauron_g12")
    assert draft(hass, fid)["helpers"] == config["helpers"]


async def test_fixed_after_prefill_drops_schedule_and_prefill(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    _, fid = await start(hass, pln_config())
    result, _ = await save_prefill(hass, fid)
    flow = hass.config_entries.options._progress[fid]
    flow._source_original = selected_source(flow._draft, flow._source_ref)
    await flow._save_fixed_source()
    saved = draft(hass, fid)
    buy = saved["sources"]["buy"]
    assert buy["mode"] == "fixed"
    assert "schedule" not in buy
    assert "prefill" not in json.dumps(buy)
    assert saved["settings"]["buy_rate"] == result.values["buy_rate"]


# --- operator, offer and charges steps (tariff rates, flow §1.5) -----------------


class Flow:
    """One flow of any kind (new entry, Options, Reconfigure) at the Tariffs menu."""

    def __init__(self, hass, manager, fid):
        self.hass, self.manager, self.fid = hass, manager, fid

    async def configure(self, data):
        return await self.manager.async_configure(self.fid, data)

    @property
    def draft(self):
        return self.manager._progress[self.fid]._draft

    async def to_schedule(self, tariff, winter=False):
        await self.configure({"next_step_id": "tariffs"})
        await self.configure({"next_step_id": "tariff_buy"})
        result = await self.configure({"mode": "schedule"})
        assert result["step_id"] == "tariff_schedule"
        return await self.configure({"tariff": tariff, "meter_winter_clock": winter})

    async def prefill(
        self, tariff, offer, *, phases="one_phase", months="1", band="2800"
    ):
        result = await self.to_schedule(tariff)
        if result["step_id"] == "tariff_operator":
            result = await self.configure({"operator": "pge"})
        assert result["step_id"] == "tariff_offer"
        result = await self.configure({"offer": offer})
        assert result["step_id"] == "tariff_charges"
        return await self.configure(
            {"phases": phases, "billing_months": months, "consumption_max_kwh": band}
        )


async def open_flow(hass, kind, config=None):
    if kind == "new":
        manager = hass.config_entries.flow
        result = await manager.async_init(
            "energy_compass", context={"source": config_entries.SOURCE_USER}
        )
        fid = result["flow_id"]
        await manager.async_configure(
            fid,
            {
                "name": "Fresh",
                "currency": "PLN",
                "timezone": "Europe/Warsaw",
                "preset": "generic",
                "settlement": "generic",
                "inverter": "generic",
                "pv_enabled": False,
                "battery_enabled": False,
            },
        )
        return Flow(hass, manager, fid)
    entry = MockConfigEntry(
        domain="energy_compass", data=config or pln_config(), version=3
    )
    entry.add_to_hass(hass)
    if kind == "options":
        manager = hass.config_entries.options
        result = await manager.async_init(entry.entry_id)
    else:
        manager = hass.config_entries.flow
        result = await manager.async_init(
            "energy_compass",
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
    return Flow(hass, manager, result["flow_id"])


KINDS = pytest.mark.parametrize("kind", ["new", "options", "reconfigure"])


def field_options(result, name):
    for marker, field in result["data_schema"].schema.items():
        if str(marker) == name:
            return field.config["options"]
    raise AssertionError(f"no field {name}")


def option_values(result, name):
    return [option["value"] for option in field_options(result, name)]


@KINDS
async def test_flow_pge_g12_ure_prefills_and_shows_values(
    recorder_mock, hass, enable_custom_integrations, freezer, kind
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, kind)
    result = await flow.prefill("pge_g12", "pge-ure-2026")
    assert result["step_id"] == "tariff_values"
    settings = flow.draft["settings"]
    assert settings["buy_rate"] == 0.5706
    assert settings["buy_off_peak_rate"] == 0.3768
    assert settings["buy_distribution_rate"] == 0.4449
    assert settings["buy_distribution_off_peak_rate"] == 0.12
    assert settings["buy_distribution_mode"] == "added"
    assert settings["monthly_charge"] == 37.12
    detail = result["description_placeholders"]["detail"]
    assert detail.startswith("Rates pre-filled from PGE Obrót: Taryfa G PGE Obrót 2026")
    assert "PGE Dystrybucja tariff 2026, valid 2026-01-01–2026-12-31" in detail
    prefill = flow.draft["sources"]["buy"]["schedule"]["prefill"]
    assert prefill["offer"] == "pge-ure-2026" and prefill["operator"] == "pge"
    # The values screen is the editable next step; submitting it keeps the values.
    done = await flow.configure({})
    assert done["step_id"] == "tariffs"
    assert flow.draft["settings"]["buy_rate"] == 0.5706


async def test_flow_from_the_source_list_returns_there_after_the_values(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["sources"]["buy"].update(mode="schedule", fixed=None, schedule=SCHEDULE_PGE)
    flow = await open_flow(hass, "options", config)
    await flow.configure({"next_step_id": "sources"})
    inventory = await flow.configure({"next_step_id": "source_inventory"})
    selector_field = next(
        v for k, v in inventory["data_schema"].schema.items() if str(k) == "source"
    )
    index = next(
        o["value"]
        for o in selector_field.config["options"]
        if o["label"].startswith("Buy")
    )
    await flow.configure({"source": index})
    result = await flow.configure({"next_step_id": "source_edit"})
    assert result["step_id"] == "tariff_schedule"
    await flow.configure({"tariff": "pge_g12", "meter_winter_clock": False})
    await flow.configure({"offer": "pge-ure-2026"})
    values = await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    assert values["step_id"] == "tariff_values"
    assert (await flow.configure({}))["step_id"] == "sources"


async def test_flow_values_screen_lists_the_helpers_it_unbound(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["helpers"] = {"buy_rate": HELPER, "monthly_charge": HELPER}
    hass.states.async_set("sensor.rate", "1")
    flow = await open_flow(hass, "options", config)
    result = await flow.prefill("pge_g12", "pge-ure-2026")
    assert (
        "Helper bindings removed for: buy_rate, monthly_charge."
        in (result["description_placeholders"]["detail"])
    )
    assert flow.draft["helpers"] == {}


@KINDS
async def test_flow_g11_asks_operator(
    recorder_mock, hass, enable_custom_integrations, freezer, kind
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, kind)
    result = await flow.to_schedule("g11")
    assert result["step_id"] == "tariff_operator"
    assert option_values(result, "operator") == [
        "pge",
        "tauron",
        "enea",
        "energa",
        "stoen",
    ]
    assert default_of(result, "operator") == "pge"
    assert field_options(result, "operator")[0]["label"] == "PGE Dystrybucja"
    offer = await flow.configure({"operator": "tauron"})
    assert offer["step_id"] == "tariff_offer"
    offers = option_values(offer, "offer")
    assert offers[0] == "tauron-ure-2026"
    assert "pge-ure-2026" not in offers
    assert offers[-2:] == ["distribution_only", "manual"]
    assert default_of(offer, "offer") == "tauron-ure-2026"
    charges = await flow.configure({"offer": "tauron-ure-2026"})
    values = await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    assert charges["step_id"] == "tariff_charges"
    assert values["step_id"] == "tariff_values"
    assert flow.draft["settings"]["buy_rate"] == 0.502
    assert flow.draft["settings"]["buy_distribution_rate"] == 0.2899
    assert flow.draft["sources"]["buy"]["schedule"]["tariff"] == "g11"


@KINDS
async def test_flow_tauron_g13_three_rates(
    recorder_mock, hass, enable_custom_integrations, freezer, kind
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, kind)
    result = await flow.prefill("tauron_g13", "tauron-ure-2026")
    assert result["step_id"] == "tariff_values"
    settings = flow.draft["settings"]
    assert (
        settings["buy_rate"],
        settings["buy_mid_peak_rate"],
        settings["buy_off_peak_rate"],
    ) == (0.783, 0.4718, 0.426)
    assert (
        settings["buy_distribution_rate"],
        settings["buy_distribution_mid_peak_rate"],
        settings["buy_distribution_off_peak_rate"],
    ) == (0.4333, 0.2638, 0.0827)
    assert settings["monthly_charge"] == 35.82
    build_problem(flow.draft, {}, datetime.fromisoformat(NOW))


async def test_flow_enea_g13active_distribution_only_fails_closed_until_typed(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, "options")
    offer = await flow.to_schedule("enea_g13active")
    assert offer["step_id"] == "tariff_offer"
    assert option_values(offer, "offer") == ["distribution_only", "manual"]
    assert default_of(offer, "offer") == "distribution_only"
    assert "No seller price for this group" in offer["description_placeholders"]["note"]
    await flow.configure({"offer": "distribution_only"})
    result = await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    assert result["step_id"] == "tariff_values"
    settings = flow.draft["settings"]
    assert (
        settings["buy_rate"],
        settings["buy_mid_peak_rate"],
        settings["buy_off_peak_rate"],
    ) == (0.0, 0.0, 0.0)
    assert (
        settings["buy_distribution_rate"],
        settings["buy_distribution_mid_peak_rate"],
        settings["buy_distribution_off_peak_rate"],
    ) == (0.3467, 0.2891, 0.1165)
    assert settings["monthly_charge"] == 37.65
    detail = result["description_placeholders"]["detail"]
    assert "Distribution rates pre-filled from the Enea Operator tariff 2026" in detail
    assert "net energy price plus the excise of 0.005 PLN/kWh" in detail
    assert flow.draft["sources"]["buy"]["schedule"]["prefill"]["offer"] is None
    with pytest.raises(InputError, match="tariff schedule needs positive buy rates"):
        build_problem(flow.draft, {}, datetime.fromisoformat(NOW))
    typed = await flow.configure(
        {"buy_rate": 0.7, "buy_mid_peak_rate": 0.5, "buy_off_peak_rate": 0.4}
    )
    assert typed["step_id"] == "tariffs"
    build_problem(flow.draft, {}, datetime.fromisoformat(NOW))
    prefill = flow.draft["sources"]["buy"]["schedule"]["prefill"]
    assert prefill["values"]["buy_rate"] == 0.0


@KINDS
async def test_flow_manual_keeps_today_behaviour(
    recorder_mock, hass, enable_custom_integrations, freezer, kind
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, kind)
    before = dict(flow.draft["settings"])
    offer = await flow.to_schedule("pge_g12")
    assert offer["step_id"] == "tariff_offer"
    result = await flow.configure({"offer": "manual"})
    assert result["step_id"] == "tariffs"
    assert flow.draft["sources"]["buy"]["schedule"] == SCHEDULE_PGE
    assert flow.draft["settings"] == before


async def reopen_schedule(flow, tariff):
    await flow.configure({"next_step_id": "tariff_buy"})
    await flow.configure({"mode": "schedule"})
    return await flow.configure({"tariff": tariff, "meter_winter_clock": False})


async def test_flow_defaults_from_stored_prefill(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, "options")
    await flow.prefill(
        "tauron_g12",
        "energa-podstawowa-2-lata",
        phases="three_phase",
        months="2",
        band="1200",
    )
    await flow.configure({})
    offer = await reopen_schedule(flow, "tauron_g12")
    assert default_of(offer, "offer") == "energa-podstawowa-2-lata"
    charges = await flow.configure({"offer": "energa-podstawowa-2-lata"})
    assert default_of(charges, "phases") == "three_phase"
    assert default_of(charges, "billing_months") == "2"
    assert default_of(charges, "consumption_max_kwh") == "1200"
    # A distribution-only prefill is offered again as distribution only.
    await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    await flow.configure({})
    await reopen_schedule(flow, "tauron_g12")
    await flow.configure({"offer": "distribution_only"})
    await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    await flow.configure({})
    offer = await reopen_schedule(flow, "tauron_g12")
    assert default_of(offer, "offer") == "distribution_only"


async def test_flow_prefill_of_another_operator_does_not_force_manual(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, "options")
    await flow.prefill("pge_g12", "pge-ure-2026")
    await flow.configure({})
    assert flow.draft["sources"]["buy"]["schedule"]["prefill"]["operator"] == "pge"
    offer = await reopen_schedule(flow, "tauron_g12")
    assert offer["step_id"] == "tariff_offer"
    assert default_of(offer, "offer") == "tauron-ure-2026"


async def test_flow_existing_schedule_without_prefill_defaults_to_manual(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    config = pln_config()
    config["sources"]["buy"].update(mode="schedule", fixed=None, schedule=SCHEDULE_PGE)
    config["settings"].update(buy_rate=0.8, buy_off_peak_rate=0.4)
    flow = await open_flow(hass, "options", config)
    await flow.configure({"next_step_id": "tariffs"})
    await flow.configure({"next_step_id": "tariff_buy"})
    await flow.configure({"mode": "schedule"})
    offer = await flow.configure({"tariff": "pge_g12", "meter_winter_clock": False})
    assert default_of(offer, "offer") == "manual"


async def test_flow_enea_g12_hours_then_offer(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, "options")
    hours = await flow.to_schedule("enea_g12")
    assert hours["step_id"] == "tariff_schedule_hours"
    offer = await flow.configure({"night_start": "22", "afternoon_start": "13"})
    assert offer["step_id"] == "tariff_offer"
    assert default_of(offer, "offer") == "enea-ure-2026"
    await flow.configure({"offer": "enea-ure-2026"})
    result = await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    assert result["step_id"] == "tariff_values"
    schedule = flow.draft["sources"]["buy"]["schedule"]
    assert schedule["params"] == {"night_start": 22, "afternoon_start": 13}
    assert schedule["prefill"]["operator"] == "enea"
    assert flow.draft["settings"]["buy_rate"] == 0.5829
    assert flow.draft["settings"]["monthly_charge"] == 37.65


async def test_offer_step_shows_year_and_stale_note(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to("2027-01-05T10:00:00+00:00")
    flow = await open_flow(hass, "options")
    offer = await flow.to_schedule("pge_g12")
    text = offer["description_placeholders"]
    assert text["tariff"] == "PGE Dystrybucja"
    assert text["year"] == "2026"
    assert text["valid"] == "2026-01-01 – 2026-12-31"
    assert text["as_of"]
    assert text["note"] == (
        "Warning: the bundled 2026 tariff ended 2026-12-31; the rates are out of date."
    )
    labels = {o["value"]: o["label"] for o in field_options(offer, "offer")}
    assert labels["energa-podstawowa-2-lata"].endswith("(no longer offered)")
    assert not labels["pge-ure-2026"].endswith("(no longer offered)")
    # Values are still written as they are in the snapshot.
    await flow.configure({"offer": "pge-ure-2026"})
    await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    assert flow.draft["settings"]["buy_rate"] == 0.5706


async def test_offer_step_is_labelled_in_polish(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to("2027-01-05T10:00:00+00:00")
    hass.config.language = "pl"
    flow = await open_flow(hass, "options")
    offer = await flow.to_schedule("pge_g12")
    labels = {o["value"]: o["label"] for o in field_options(offer, "offer")}
    assert labels["manual"] == "Stawki wpiszę sam"
    assert "taryfa sprzedawcy z urzędu (URE)" in labels["pge-ure-2026"]
    assert offer["description_placeholders"]["note"].startswith("Uwaga:")
    await flow.configure({"offer": "manual"})


@pytest.mark.parametrize(
    ("tariff", "months", "edges"),
    [
        ("pge_g12", ["1", "2", "6"], ["500", "1200", "2800", "above"]),
        ("tauron_g12", ["1", "2", "6", "12"], ["500", "1200", "2800", "above"]),
        ("enea_g12", ["1", "2", "6", "12"], ["499", "1200", "2800", "above"]),
        ("energa_g12", ["1", "2"], ["499", "1200", "2800", "above"]),
        ("stoen_g12", ["1", "6", "12"], ["500", "1200", "2800", "above"]),
    ],
)
async def test_billing_options_follow_operator(
    recorder_mock, hass, enable_custom_integrations, freezer, tariff, months, edges
):
    freezer.move_to(NOW)
    flow = await open_flow(hass, "options")
    offer = await flow.to_schedule(tariff)
    if tariff == "enea_g12":
        offer = await flow.configure({"night_start": "22", "afternoon_start": "13"})
    offer_id = option_values(offer, "offer")[0]
    charges = await flow.configure({"offer": offer_id})
    assert charges["step_id"] == "tariff_charges"
    assert option_values(charges, "billing_months") == months
    assert option_values(charges, "consumption_max_kwh") == edges
    assert option_values(charges, "phases") == ["one_phase", "three_phase"]
    assert default_of(charges, "phases") == "one_phase"
    assert default_of(charges, "billing_months") == "1"
    assert default_of(charges, "consumption_max_kwh") == "2800"
    labels = [o["label"] for o in field_options(charges, "consumption_max_kwh")]
    assert labels[0] == f"up to {edges[0]} kWh/year"
    assert labels[-1] == "above 2800 kWh/year"
    assert field_options(charges, "billing_months")[0]["label"] == "monthly"


async def test_charges_labels_in_polish(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(NOW)
    hass.config.language = "pl"
    flow = await open_flow(hass, "options")
    await flow.to_schedule("tauron_g12")
    charges = await flow.configure({"offer": "tauron-ure-2026"})
    assert [o["label"] for o in field_options(charges, "billing_months")] == [
        "co miesiąc",
        "co 2 miesiące",
        "co 6 miesięcy",
        "co 12 miesięcy",
    ]
    assert field_options(charges, "consumption_max_kwh")[-1]["label"] == (
        "powyżej 2800 kWh/rok"
    )
    assert [o["label"] for o in field_options(charges, "phases")] == [
        "Jedna faza",
        "Trzy fazy",
    ]


async def test_charges_with_a_rejected_prefill_re_show_the_form(
    recorder_mock, hass, enable_custom_integrations, freezer, monkeypatch
):
    from custom_components.energy_compass import source_flow

    freezer.move_to(NOW)
    flow = await open_flow(hass, "options")
    await flow.to_schedule("pge_g12")
    await flow.configure({"offer": "pge-ure-2026"})
    before = flow.draft

    def reject(*args, **kwargs):
        raise InputError("monthly_charge must be positive")

    monkeypatch.setattr(source_flow.SourceEditor, "_store_schedule_source", reject)
    result = await flow.configure(
        {"phases": "one_phase", "billing_months": "1", "consumption_max_kwh": "2800"}
    )
    assert result["step_id"] == "tariff_charges"
    assert result["errors"] == {"base": "invalid_input"}
    assert (
        "monthly_charge must be positive"
        in (result["description_placeholders"]["detail"])
    )
    assert flow.draft is before


def test_new_strings_in_every_translation_file_cover_the_placeholders():
    for file in ("strings.json", "translations/en.json", "translations/pl.json"):
        doc = json.loads((COMPONENT_DIR / file).read_text())
        for section in ("config", "options"):
            steps = doc[section]["step"]
            for placeholder in ("{tariff}", "{year}", "{valid}", "{as_of}", "{note}"):
                assert placeholder in steps["tariff_offer"]["description"], (
                    file,
                    section,
                )
            assert "{detail}" in steps["tariff_charges"]["description"]
            assert "{detail}" in steps["tariff_values"]["description"]


def _prefilled_preview_config(**settings):
    """A G11 buy schedule carrying the provenance PGE's URE offer would store."""
    from custom_components.energy_compass.sources import rates

    config = pln_config()
    config["settings"].update(settings)
    result = rates.compute_prefill(
        "g11",
        "pge",
        "pge-ure-2026",
        "one_phase",
        1,
        2800,
        values=config["settings"],
    )
    config["settings"].update(result.values)
    config["sources"]["buy"].update(
        mode="schedule",
        fixed=None,
        schedule=TariffSchedule("g11", prefill=result.prefill).to_dict(),
    )
    return config, result


PREFILL_LINE = (
    "Rates pre-filled from PGE Obrót: Taryfa G PGE Obrót 2026 (sprzedawca z "
    "urzędu) (PGE Dystrybucja tariff 2026, "
    "valid 2026-01-01–2026-12-31, as of "
)


def test_preview_prefill_line():
    config, result = _prefilled_preview_config()
    text = _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))
    assert PREFILL_LINE in text
    assert f"as of {result.prefill.as_of})" in text
    assert "edited since" not in text
    assert "Note:" not in text
    assert text.index("before multiplier") < text.index("Rates pre-filled")


def test_preview_counts_edited_values():
    config, _ = _prefilled_preview_config()
    config["settings"]["buy_rate"] += 0.1
    config["settings"]["buy_distribution_rate"] += 0.1
    text = _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))
    assert "; 2 values edited since" in text
    config["settings"]["buy_distribution_rate"] -= 0.1
    text = _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))
    assert "; 1 values edited since" in text


def test_preview_stale_after_valid_to():
    config, _ = _prefilled_preview_config()
    before = config["settings"].copy()
    now = datetime(2027, 1, 1, 0, 30, tzinfo=ZoneInfo("Europe/Warsaw"))
    text = _preview(config, now)
    assert (
        "Note: the pre-filled rates are out of date (the 2026 tariff ended "
        "2026-12-31); values are unchanged — pick the offer again or edit "
        "Tariffs → Values."
    ) in text
    assert config["settings"] == before
    fresh = _preview(
        config, datetime(2026, 12, 31, 22, tzinfo=ZoneInfo("Europe/Warsaw"))
    )
    assert "out of date" not in fresh


def test_preview_newer_snapshot_note(monkeypatch):
    import copy

    from custom_components.energy_compass.sources import rates

    config, _ = _prefilled_preview_config()
    snapshot = copy.deepcopy(rates.SNAPSHOT)
    snapshot["operators"]["pge"]["tariffYear"] = 2027
    monkeypatch.setattr(rates, "SNAPSHOT", snapshot)
    text = _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))
    assert (
        "Note: newer rates are bundled (tariff 2027): pick the offer again in "
        "Tariffs → Buy source."
    ) in text
    assert "out of date" not in text


def test_preview_vat_kept_note():
    config, result = _prefilled_preview_config(sell_apply_vat=True, vat_percent=8.0)
    assert "vat_percent" not in result.values
    text = _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))
    assert (
        "Note: VAT is 8 % (shared with the sell side); the offer assumes 23 %."
    ) in text
    # A written VAT (23) gives no note.
    config, result = _prefilled_preview_config()
    assert result.values["vat_percent"] == 23.0
    assert "VAT is" not in _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))


def test_preview_without_prefill_unchanged():
    now = datetime(2026, 7, 1, 10, tzinfo=UTC)
    text = _preview(_schedule_preview_config("g11"), now)
    assert text == (
        "Buy source: tariff schedule G11 (any operator); single rate 0.8 "
        "PLN/kWh before multiplier" + SUFFIX.format(first=0.8)
    )
    text = _preview(_g13_preview_config("tauron_g13"), now)
    assert "pre-filled" not in text and "Note:" not in text
    assert text.endswith(SUFFIX.format(first=0.6))


def test_preview_survives_offer_dropped_from_snapshot(monkeypatch):
    import copy

    from custom_components.energy_compass.sources import rates

    config, _ = _prefilled_preview_config()
    snapshot = copy.deepcopy(rates.SNAPSHOT)
    del snapshot["offers"]["pge-ure-2026"]
    snapshot["operators"]["pge"]["tariffYear"] = 2027
    monkeypatch.setattr(rates, "SNAPSHOT", snapshot)
    text = _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))
    assert (
        "Rates pre-filled from pge-ure-2026 (PGE Dystrybucja tariff 2026, "
        "valid 2026-01-01–2026-12-31, as of "
    ) in text
    assert "newer rates are bundled (tariff 2027)" in text


def test_preview_survives_operator_dropped_from_snapshot(monkeypatch):
    import copy

    from custom_components.energy_compass.sources import rates

    config, _ = _prefilled_preview_config()
    snapshot = copy.deepcopy(rates.SNAPSHOT)
    del snapshot["offers"]["pge-ure-2026"]
    del snapshot["operators"]["pge"]
    monkeypatch.setattr(rates, "SNAPSHOT", snapshot)
    text = _preview(config, datetime(2026, 7, 1, 10, tzinfo=UTC))
    assert (
        "Rates pre-filled from pge-ure-2026 (pge tariff 2026, "
        "valid 2026-01-01–2026-12-31, as of "
    ) in text
    assert "newer rates are bundled" not in text
