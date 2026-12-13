"""The repair issue that tells HACS users the local engine is legacy (docs/PRD.md S-001)."""

import json
import re
from pathlib import Path

import pytest
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.energy_compass.settings import (
    DOMAIN,
    ENGINE_LEGACY_ISSUE,
    default_configuration,
)

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / DOMAIN


def _entry(hass, title):
    config = default_configuration("EUR", "UTC")
    config["settings"].update(
        horizon_hours=1, display_horizon_hours=1, reference_horizon_hours=1
    )
    entry = MockConfigEntry(domain=DOMAIN, data=config, title=title, version=2)
    entry.add_to_hass(hass)
    return entry


async def _setup(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def _issue(hass):
    return ir.async_get(hass).async_get_issue(DOMAIN, ENGINE_LEGACY_ISSUE)


@pytest.mark.parametrize("language,guide", [("en", "en"), ("pl", "pl"), ("de", "en")])
async def test_notice_is_raised_with_a_guide_link_in_the_ha_language(
    recorder_mock, hass, enable_custom_integrations, language, guide
):
    hass.config.language = language
    entry = _entry(hass, "Notice")
    await _setup(hass, entry)

    issue = _issue(hass)
    assert issue is not None
    assert issue.translation_key == ENGINE_LEGACY_ISSUE
    assert issue.severity == ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.learn_more_url.endswith(f"/docs/guide.{guide}.md#migrating-to-1-0")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_ignored_notice_stays_ignored_after_a_reload(
    recorder_mock, hass, enable_custom_integrations
):
    entry = _entry(hass, "Ignored")
    await _setup(hass, entry)
    ir.async_ignore_issue(hass, DOMAIN, ENGINE_LEGACY_ISSUE, True)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _issue(hass).dismissed_version is not None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_notice_leaves_with_the_last_entry(
    recorder_mock, hass, enable_custom_integrations
):
    first, second = _entry(hass, "First"), _entry(hass, "Second")
    await _setup(hass, first)
    if second.state.value != "loaded":
        await _setup(hass, second)

    await hass.config_entries.async_remove(first.entry_id)
    assert _issue(hass) is not None

    await hass.config_entries.async_remove(second.entry_id)
    assert _issue(hass) is None


@pytest.mark.parametrize(
    "name,claims",
    [
        ("strings.json", ("legacy", "network", "credential", "stay on 0.1.x")),
        ("translations/en.json", ("legacy", "network", "credential", "stay on 0.1.x")),
        ("translations/pl.json", ("legacy", "sieci", "klucz", "zostać przy 0.1.x")),
    ],
)
def test_notice_text_names_what_1_0_requires(name, claims):
    text = json.loads((INTEGRATION / name).read_text(encoding="utf-8"))["issues"][
        ENGINE_LEGACY_ISSUE
    ]
    body = f"{text['title']} {text['description']}"
    for claim in claims:
        assert claim in body
    assert not re.search(r"https?://", body)  # hassfest: links go in learn_more_url


@pytest.mark.parametrize("language", ["en", "pl"])
def test_linked_guide_section_exists(language):
    guide = (ROOT / "docs" / f"guide.{language}.md").read_text(encoding="utf-8")
    assert '<a id="migrating-to-1-0"></a>' in guide
    page = (ROOT / "docs" / f"guide.{language}.html").read_text(encoding="utf-8")
    assert 'id="migrating-to-1-0"' in page


@pytest.mark.parametrize(
    "name,marker", [("README.md", "legacy"), ("README.pl.md", "legacy")]
)
def test_readme_says_legacy_before_the_first_section(name, marker):
    intro = (ROOT / name).read_text(encoding="utf-8").split("\n## ", 1)[0]
    assert marker in intro
    assert "#migrating-to-1-0" in intro
