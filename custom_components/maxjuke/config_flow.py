"""Config flow for the MAX Juke integration."""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback

from .const import (
    CONF_ADDRESS,
    CONF_CHANNEL,
    CONF_POLL_INTERVAL,
    CONF_VOLUME_METHOD,
    DEFAULT_CHANNEL,
    DEFAULT_NAME,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_VOLUME_METHOD,
    DOMAIN,
    VOLUME_METHODS,
)
from .rfcomm import TransportError, create_transport

_LOGGER = logging.getLogger(__name__)

# Plain ``str`` in the schema: a regex validator closure cannot survive
# voluptuous_serialize, and ``cv.matches_regex`` does not exist in every
# supported Home Assistant version.
MAC_RE = re.compile(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")

# How long the form may spend probing the speaker before it gives up.
TEST_BUDGET = 20.0


def _test_connection(address: str, channel: int) -> bool:
    """Open and immediately drop an RFCOMM link.  Runs in the executor."""
    try:
        transport = create_transport(address, channel,
                                     connect_timeout=2.0,
                                     total_budget=TEST_BUDGET)
    except TransportError as exc:
        # WARNING on purpose: this is the only place that explains *why* the
        # form says "cannot connect", and the message carries every transport's
        # own reason (permissions, refused channels, budget exhausted, ...).
        _LOGGER.warning("RFCOMM connection test to %s (channel %s) failed: %s",
                        address, channel or "auto", exc)
        return False
    transport.close()
    _LOGGER.info("RFCOMM connection test to %s succeeded", address)
    return True


class MaxJukeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial configuration."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the speaker's Bluetooth address."""
        errors: dict[str, str] = {}

        if user_input is not None:
            address = str(user_input.get(CONF_ADDRESS, "")).strip().upper()
            if not MAC_RE.fullmatch(address):
                errors[CONF_ADDRESS] = "invalid_address"

            channel = int(user_input.get(CONF_CHANNEL, DEFAULT_CHANNEL))
            if not errors:
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured()

                try:
                    connected = await self.hass.async_add_executor_job(
                        _test_connection, address, channel)
                except Exception:  # noqa: BLE001 - anything here is "no link"
                    _LOGGER.exception("connection test crashed")
                    connected = False

                if not connected:
                    errors["base"] = "cannot_connect"
                else:
                    return self.async_create_entry(
                        title=str(user_input.get("name") or DEFAULT_NAME),
                        data={
                            CONF_ADDRESS: address,
                            CONF_CHANNEL: channel,
                            CONF_POLL_INTERVAL: int(
                                user_input.get(CONF_POLL_INTERVAL,
                                               DEFAULT_POLL_INTERVAL)),
                            CONF_VOLUME_METHOD: user_input.get(
                                CONF_VOLUME_METHOD, DEFAULT_VOLUME_METHOD),
                        },
                    )

        schema = vol.Schema(
            {
                vol.Required("name", default=DEFAULT_NAME): str,
                vol.Required(CONF_ADDRESS, default=""): str,
                vol.Required(CONF_CHANNEL, default=DEFAULT_CHANNEL):
                    vol.All(vol.Coerce(int), vol.Range(min=0, max=30)),
                vol.Required(CONF_POLL_INTERVAL, default=DEFAULT_POLL_INTERVAL):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=300)),
                vol.Required(CONF_VOLUME_METHOD,
                             default=DEFAULT_VOLUME_METHOD): vol.In(VOLUME_METHODS),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema,
                                    errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return MaxJukeOptionsFlow()


class MaxJukeOptionsFlow(OptionsFlow):
    """Let the poll interval, channel and volume method be changed later.

    ``OptionsFlow`` only grew a ``config_entry`` property after 2024.6, so the
    entry is resolved from the flow handler when the property is missing.
    """

    def _current(self) -> dict[str, Any]:
        try:
            entry = getattr(self, "config_entry", None)
        except Exception:  # noqa: BLE001 - the entry may have vanished
            entry = None
        if entry is None:
            entry = self.hass.config_entries.async_get_entry(self.handler)
        if entry is None:
            return {}
        return {**entry.data, **entry.options}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current = self._current()
        schema = vol.Schema(
            {
                vol.Required(CONF_POLL_INTERVAL,
                             default=int(current.get(CONF_POLL_INTERVAL,
                                                      DEFAULT_POLL_INTERVAL))):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=300)),
                vol.Required(CONF_CHANNEL,
                             default=int(current.get(CONF_CHANNEL,
                                                     DEFAULT_CHANNEL))):
                    vol.All(vol.Coerce(int), vol.Range(min=0, max=30)),
                vol.Required(CONF_VOLUME_METHOD,
                             default=current.get(CONF_VOLUME_METHOD,
                                                 DEFAULT_VOLUME_METHOD)):
                    vol.In(VOLUME_METHODS),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
