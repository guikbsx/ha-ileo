"""Link the cost statistic to the Energy dashboard, when the user asks for it.

Home Assistant has no public API to change the dashboard preferences: this goes
through the manager its own editor saves with. It may change without notice, so
it is imported late and every failure is caught: the price must be saved anyway,
and the user can still choose the statistic by hand.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant

from .statistics import statistic_ids

if TYPE_CHECKING:
    from homeassistant.components.energy.data import EnergyManager, SourceType

_LOGGER = logging.getLogger(__name__)

ENERGY_DOMAIN = "energy"


async def _async_manager(hass: HomeAssistant) -> EnergyManager | None:
    if ENERGY_DOMAIN not in hass.config.components:
        return None
    from homeassistant.components.energy.data import (  # noqa: PLC0415
        async_get_manager,
    )

    return await async_get_manager(hass)


def _lacks_cost(source: SourceType, consumption_id: str) -> bool:
    """Whether this is the water source of the contract, without any cost."""
    return (
        source["type"] == "water"
        and source["stat_energy_from"] == consumption_id
        and source.get("stat_cost") is None
        and source.get("entity_energy_price") is None
        and source.get("number_energy_price") is None
    )


async def async_can_link_cost(hass: HomeAssistant, contract: str) -> bool:
    """Whether the dashboard has the water source of the contract, without a cost."""
    consumption_id, _ = statistic_ids(contract)
    try:
        manager = await _async_manager(hass)
        return (
            manager is not None
            and manager.data is not None
            and any(
                _lacks_cost(source, consumption_id)
                for source in manager.data["energy_sources"]
            )
        )
    except Exception:
        _LOGGER.warning("Unable to read the Energy dashboard", exc_info=True)
        return False


async def async_link_cost(hass: HomeAssistant, contract: str) -> None:
    """Add the cost statistic to the water source of the contract.

    Other sources, and a cost chosen by the user, are left alone.
    """
    consumption_id, cost_id = statistic_ids(contract)
    try:
        manager = await _async_manager(hass)
        if manager is None or manager.data is None:
            return
        sources: list[SourceType] = []
        changed = False
        for source in manager.data["energy_sources"]:
            if source["type"] == "water" and _lacks_cost(source, consumption_id):
                sources.append({**source, "stat_cost": cost_id})
                changed = True
            else:
                sources.append(source)
        if changed:
            await manager.async_update({**manager.data, "energy_sources": sources})
    except Exception:
        _LOGGER.warning(
            "Unable to add the water cost to the Energy dashboard", exc_info=True
        )
