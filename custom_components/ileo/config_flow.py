"""Config flow of the Iléo integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import probatio

from .api import IleoClient
from .const import (
    CONF_CONTRACT,
    CONF_LINK_COST,
    CONF_PRICE,
    CONF_PRICE_ENTITY,
    DOMAIN,
)
from .coordinator import IleoConfigEntry
from .dashboard import async_can_link_cost, async_link_cost
from .models import (
    IleoAuthError,
    IleoConnectionError,
    IleoContract,
    IleoContractError,
    IleoError,
)
from .statistics import statistic_names

_LOGGER = logging.getLogger(__name__)

_EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="email")
)
_PASSWORD_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)

STEP_USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_EMAIL): _EMAIL_SELECTOR,
        probatio.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
    }
)
STEP_REAUTH_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_PASSWORD): _PASSWORD_SELECTOR}
)
OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_PRICE): NumberSelector(
            NumberSelectorConfig(
                min=0,
                max=100,
                step="any",
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="€/m³",
            )
        ),
        probatio.Optional(CONF_PRICE_ENTITY): EntitySelector(
            EntitySelectorConfig(domain=["sensor", "input_number", "number"])
        ),
    }
)


async def _async_login(
    hass: HomeAssistant, email: str, password: str, contract: str | None = None
) -> tuple[list[IleoContract], dict[str, str]]:
    """Try to sign in; return the contracts of the account and the form errors.

    With `contract`, also check that the portal can select that contract.
    """
    session = async_create_clientsession(hass, auto_cleanup=False)
    try:
        client = IleoClient(session, email, password, contract=contract)
        return await client.async_login(), {}
    except IleoAuthError:
        return [], {"base": "invalid_auth"}
    except IleoConnectionError:
        return [], {"base": "cannot_connect"}
    except IleoContractError:
        return [], {"base": "contract_not_found"}
    except IleoError:
        _LOGGER.exception("Unexpected response from the Iléo portal")
        return [], {"base": "unknown"}
    finally:
        session.detach()


class IleoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a contract of an Iléo account.

    One config entry follows one contract: an account with several contracts
    is added once per contract.
    """

    VERSION = 1

    def __init__(self) -> None:
        self._credentials: dict[str, str] = {}
        self._contracts: list[IleoContract] = []

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip().lower()
            password = user_input[CONF_PASSWORD]
            contracts, errors = await _async_login(self.hass, email, password)
            if not errors:
                configured = self._async_current_ids()
                self._credentials = {CONF_EMAIL: email, CONF_PASSWORD: password}
                self._contracts = [c for c in contracts if c.number not in configured]
                if not self._contracts:
                    return self.async_abort(reason="already_configured")
                if len(self._contracts) == 1:
                    return await self._async_create_entry(self._contracts[0].number)
                return await self.async_step_contract()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_SCHEMA, {CONF_EMAIL: (user_input or {}).get(CONF_EMAIL)}
            ),
            errors=errors,
        )

    async def async_step_contract(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick one of the contracts of the account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            contract = user_input[CONF_CONTRACT]
            _, errors = await _async_login(
                self.hass, **self._credentials, contract=contract
            )
            if not errors:
                return await self._async_create_entry(contract)
        options = [
            SelectOptionDict(
                value=c.number, label=f"{c.number} – {c.label}" if c.label else c.number
            )
            for c in self._contracts
        ]
        return self.async_show_form(
            step_id="contract",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_CONTRACT): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def _async_create_entry(self, contract: str) -> ConfigFlowResult:
        await self.async_set_unique_id(contract)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"Iléo {contract}",
            data={**self._credentials, CONF_CONTRACT: contract},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            _, errors = await _async_login(
                self.hass,
                entry.data[CONF_EMAIL],
                user_input[CONF_PASSWORD],
                entry.data[CONF_CONTRACT],
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the credentials of an entry, for the same contract.

        The new account must hold the contract of the entry: its statistics
        and entities are keyed by that contract and must not start following
        another meter.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip().lower()
            password = user_input[CONF_PASSWORD]
            _, errors = await _async_login(
                self.hass, email, password, entry.data[CONF_CONTRACT]
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_EMAIL: email, CONF_PASSWORD: password}
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_SCHEMA,
                {CONF_EMAIL: (user_input or entry.data).get(CONF_EMAIL)},
            ),
            description_placeholders={"contract": entry.data[CONF_CONTRACT]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: IleoConfigEntry) -> IleoOptionsFlow:
        return IleoOptionsFlow()


class IleoOptionsFlow(OptionsFlowWithReload):
    """Options: water price used for the cost statistic."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        contract = self.config_entry.data[CONF_CONTRACT]
        if user_input is not None:
            options = dict(user_input)
            link_cost = options.pop(CONF_LINK_COST, False)
            # Without a price there is no cost statistic to link.
            if link_cost and options:
                await async_link_cost(self.hass, contract)
            return self.async_create_entry(data=options)

        _, cost_name = statistic_names(contract, self.hass.config.language)
        schema = OPTIONS_SCHEMA
        if await async_can_link_cost(self.hass, contract):
            schema = schema.extend(
                {
                    probatio.Required(CONF_LINK_COST, default=True): BooleanSelector(),
                }
            )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, self.config_entry.options
            ),
            # The price creates no entity: name the statistic to look for.
            description_placeholders={"cost_statistic": cost_name},
        )
