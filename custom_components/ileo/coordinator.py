"""Data update coordinator of the Iléo integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import math
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IleoClient
from .const import (
    CONF_CONTRACT,
    CONF_PRICE,
    CONF_PRICE_ENTITY,
    DOMAIN,
    HISTORY_DAYS,
    OUTAGE_DELAY,
    RETRY_DELAYS,
    UPDATE_INTERVAL,
)
from .models import (
    IleoAuthError,
    IleoConnectionError,
    IleoContractError,
    IleoError,
    IleoReading,
)
from .statistics import DailyDelta, async_import_statistics

_LOGGER = logging.getLogger(__name__)

type IleoConfigEntry = ConfigEntry[IleoCoordinator]


@dataclass(slots=True)
class IleoData:
    """Data exposed to the sensors."""

    readings: list[IleoReading] = field(default_factory=list)
    deltas: list[DailyDelta] = field(default_factory=list)

    @property
    def latest(self) -> IleoReading | None:
        return self.readings[-1] if self.readings else None

    @property
    def latest_index(self) -> float | None:
        for reading in reversed(self.readings):
            if reading.index is not None:
                return reading.index
        return None

    @property
    def last_day_consumption(self) -> float | None:
        return self.deltas[-1].delta if self.deltas else None


def _valid_price(value: Any) -> float | None:
    """Price in €/m³: a finite positive number, else None."""
    try:
        price = float(value)
    except TypeError, ValueError:
        return None
    return price if math.isfinite(price) and price >= 0 else None


def contract_issue_id(contract: str) -> str:
    """Id of the repair issue raised when the account lost the contract."""
    return f"contract_not_found_{contract}"


def outage_issue_id(contract: str) -> str:
    """Id of the repair issue raised when the updates keep failing."""
    return f"portal_outage_{contract}"


class IleoCoordinator(DataUpdateCoordinator[IleoData]):
    """Fetch the Iléo export every 12 hours and feed the statistics.

    After a failure, the next attempts come sooner (see `RETRY_DELAYS`).
    """

    config_entry: IleoConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: IleoConfigEntry, client: IleoClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.contract: str = entry.data[CONF_CONTRACT]
        self._failures = 0
        self._failing_since: datetime | None = None

    def price_per_m3(self) -> float | None:
        """Water price in €/m³: chosen entity, else fixed value, else none."""
        options = self.config_entry.options
        if entity_id := options.get(CONF_PRICE_ENTITY):
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                _LOGGER.warning("Water price unavailable (%s)", entity_id)
                return None
            price = _valid_price(state.state)
            if price is None:
                _LOGGER.warning("Invalid water price (%s = %s)", entity_id, state.state)
            return price
        return _valid_price(options.get(CONF_PRICE))

    def _record_failure(self, err: IleoError) -> None:
        """Log the exact cause of a failure, and alert when the outage lasts."""
        self._failures += 1
        now = dt_util.utcnow()
        if self._failing_since is None:
            self._failing_since = now
        # The error shown to the user is a general one: log the exact cause, once
        # per outage. During the setup, Home Assistant retries often.
        loaded = self.config_entry.state is ConfigEntryState.LOADED
        _LOGGER.log(
            logging.WARNING if loaded and self._failures == 1 else logging.DEBUG,
            "Fetching the Iléo export failed: %s",
            err,
        )
        if now - self._failing_since >= OUTAGE_DELAY:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                outage_issue_id(self.contract),
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="portal_outage",
                translation_placeholders={
                    "contract": self.contract,
                    "error": str(err),
                },
            )

    def _next_retry(self) -> float | None:
        """Seconds before the next attempt, or None for the usual interval."""
        if self._failures > len(RETRY_DELAYS):
            return None
        return RETRY_DELAYS[self._failures - 1].total_seconds()

    def _clear_outage(self) -> None:
        """The portal answers again."""
        self._failures = 0
        self._failing_since = None
        ir.async_delete_issue(self.hass, DOMAIN, outage_issue_id(self.contract))

    async def _async_update_data(self) -> IleoData:
        today = dt_util.now().date()
        try:
            readings = await self.client.async_get_readings(
                today - timedelta(days=HISTORY_DAYS), today
            )
        except IleoAuthError as err:
            self._clear_outage()
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except IleoContractError as err:
            self._clear_outage()
            # The user can fix this one: say so in Repairs, not only in the log.
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                contract_issue_id(self.contract),
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="contract_not_found",
                translation_placeholders={"contract": self.contract},
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="contract_not_found",
                translation_placeholders={"contract": self.contract},
            ) from err
        except IleoError as err:
            self._record_failure(err)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=(
                    "cannot_connect"
                    if isinstance(err, IleoConnectionError)
                    else "unexpected_response"
                ),
                retry_after=self._next_retry(),
            ) from err

        self._clear_outage()
        ir.async_delete_issue(self.hass, DOMAIN, contract_issue_id(self.contract))

        # A day dated in the future would block the incremental import until then.
        readings = [reading for reading in readings if reading.day <= today]
        if not readings:
            _LOGGER.info("No consumption data in the Iléo export")
            return IleoData()

        deltas = await async_import_statistics(
            self.hass,
            contract=self.contract,
            readings=readings,
            price_per_m3=self.price_per_m3(),
        )
        return IleoData(readings=readings, deltas=deltas)
