"""The imported statistics must be usable as a water source of the Energy dashboard."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant.components.energy import data as energy_data, validate
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.ileo.const import CONF_LINK_COST, CONF_PRICE
from custom_components.ileo.statistics import statistic_ids

from .conftest import CONTRACT

PARIS = ZoneInfo("Europe/Paris")
CONSUMPTION_ID, COST_ID = statistic_ids(CONTRACT)


async def _daily_changes(hass: HomeAssistant, statistic_id: str) -> dict[str, float]:
    """Return what the dashboard plots: the change of the sum for each local day."""
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2026, 10, 31, tzinfo=PARIS),
        None,
        {statistic_id},
        "day",
        None,
        {"change"},
    )
    return {
        dt_util.as_local(dt_util.utc_from_timestamp(row["start"])).date().isoformat(): (
            row["change"]
        )
        for row in result[statistic_id]
    }


@pytest.mark.usefixtures("paris", "mock_client")
async def test_statistics_are_a_valid_water_source(
    hass: HomeAssistant, mock_entry: MockConfigEntry
) -> None:
    mock_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_entry, options={CONF_PRICE: 4.0})
    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    # Configure the dashboard the way the UI does for a water source with its
    # own cost statistic.
    assert await async_setup_component(hass, "energy", {})
    manager = await energy_data.async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": [
                {
                    "type": "water",
                    "stat_energy_from": CONSUMPTION_ID,
                    "stat_cost": COST_ID,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                }
            ]
        }
    )

    # Home Assistant's own validation of the dashboard finds nothing to report.
    result = (await validate.async_validate(hass)).as_dict()
    assert result["energy_sources"] == [[]]

    # Each day shows its own consumption, on the day the water was used.
    assert await _daily_changes(hass, CONSUMPTION_ID) == {
        "2026-11-01": 0.0,
        "2026-11-02": 245.0,
        "2026-11-03": 249.0,
        "2026-11-04": 230.0,
        "2026-11-05": 232.0,
    }
    assert await _daily_changes(hass, COST_ID) == pytest.approx(
        {
            "2026-11-01": 0.0,
            "2026-11-02": 0.98,
            "2026-11-03": 0.996,
            "2026-11-04": 0.92,
            "2026-11-05": 0.928,
        }
    )


def test_dashboard_refuses_its_own_price_for_external_statistics() -> None:
    """Why the integration has its own price option and cost statistic.

    The dashboard cannot compute a cost from a price for an external statistic,
    so the cost has to be provided as a statistic.
    """
    source = {"type": "water", "stat_energy_from": CONSUMPTION_ID}

    with pytest.raises(Exception, match="xternal"):
        energy_data.WATER_SOURCE_SCHEMA({**source, "number_energy_price": 4.0})

    accepted = energy_data.WATER_SOURCE_SCHEMA({**source, "stat_cost": COST_ID})
    assert accepted["stat_cost"] == COST_ID


# --- Box of the options form ----------------------------------------------------

GRID = {"type": "grid", "stat_energy_from": "sensor.grid", "number_energy_price": 0.2}
OTHER_WATER = {"type": "water", "stat_energy_from": "sensor.garden", "stat_cost": None}
WATER = {"type": "water", "stat_energy_from": CONSUMPTION_ID, "name": "House"}


async def _dashboard(hass: HomeAssistant, *sources: dict) -> energy_data.EnergyManager:
    assert await async_setup_component(hass, "energy", {})
    manager = await energy_data.async_get_manager(hass)
    await manager.async_update({"energy_sources": list(sources)})
    return manager


async def _options_form(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return await hass.config_entries.options.async_init(entry.entry_id)


def _has_box(form: dict) -> bool:
    return CONF_LINK_COST in form["data_schema"].schema


@pytest.mark.usefixtures("paris", "mock_client")
async def test_box_links_the_cost_and_nothing_else(
    hass: HomeAssistant, mock_entry: MockConfigEntry
) -> None:
    manager = await _dashboard(hass, GRID, OTHER_WATER, WATER)
    form = await _options_form(hass, mock_entry)
    assert _has_box(form)

    # The box is ticked by default.
    await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_PRICE: 4.0}
    )
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    # Only the price is stored, and only the source of the contract is changed.
    assert mock_entry.options == {CONF_PRICE: 4.0}
    assert manager.data["energy_sources"] == [
        GRID,
        OTHER_WATER,
        {**WATER, "stat_cost": COST_ID},
    ]
    assert (await _daily_changes(hass, COST_ID))["2026-11-02"] == pytest.approx(0.98)

    # Linked: the box is not offered any more.
    form = await hass.config_entries.options.async_init(mock_entry.entry_id)
    assert not _has_box(form)


@pytest.mark.parametrize(
    "answer", [{CONF_PRICE: 4.0, CONF_LINK_COST: False}, {CONF_LINK_COST: True}]
)
@pytest.mark.usefixtures("mock_client")
async def test_box_unticked_or_without_price_changes_nothing(
    hass: HomeAssistant, mock_entry: MockConfigEntry, answer: dict
) -> None:
    manager = await _dashboard(hass, WATER)
    form = await _options_form(hass, mock_entry)
    await hass.config_entries.options.async_configure(form["flow_id"], answer)
    await hass.async_block_till_done()
    assert manager.data["energy_sources"] == [WATER]
    assert CONF_LINK_COST not in mock_entry.options


@pytest.mark.parametrize(
    "sources", [[], [OTHER_WATER], [{**WATER, "stat_cost": "sensor.my_cost"}]]
)
@pytest.mark.usefixtures("mock_client")
async def test_no_box_without_a_source_lacking_a_cost(
    hass: HomeAssistant, mock_entry: MockConfigEntry, sources: list[dict]
) -> None:
    await _dashboard(hass, *sources)
    assert not _has_box(await _options_form(hass, mock_entry))


@pytest.mark.usefixtures("mock_client")
async def test_cost_chosen_meanwhile_is_kept(
    hass: HomeAssistant, mock_entry: MockConfigEntry
) -> None:
    """The dashboard is read again when the form is submitted."""
    manager = await _dashboard(hass, WATER)
    form = await _options_form(hass, mock_entry)
    chosen = {**WATER, "stat_cost": "sensor.my_cost"}
    await manager.async_update({"energy_sources": [chosen]})
    await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_PRICE: 4.0}
    )
    await hass.async_block_till_done()
    assert manager.data["energy_sources"] == [chosen]


@pytest.mark.usefixtures("mock_client")
async def test_price_saved_even_if_the_dashboard_fails(
    hass: HomeAssistant, mock_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    await _dashboard(hass, WATER)
    form = await _options_form(hass, mock_entry)
    with patch.object(energy_data.EnergyManager, "async_update", side_effect=TypeError):
        await hass.config_entries.options.async_configure(
            form["flow_id"], {CONF_PRICE: 4.0}
        )
    await hass.async_block_till_done()
    assert mock_entry.options == {CONF_PRICE: 4.0}
    assert "Unable to add the water cost" in caplog.text

    # A dashboard that cannot be read does not prevent from setting a price.
    with patch.object(energy_data, "async_get_manager", side_effect=AttributeError):
        form = await hass.config_entries.options.async_init(mock_entry.entry_id)
    assert not _has_box(form)
