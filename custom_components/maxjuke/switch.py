"""Switch entities for the MAX Juke integration."""

from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN
from .device import MaxJukeDevice
from .entity import MaxJukeEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create every switch entity for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            MaxJukeSwitch(device, "mute", "Mute"),
            MaxJukeSwitch(device, "surround", "Surround"),
            MaxJukeSwitch(device, "dbass_beat", "D.Bass beat"),
            MaxJukeSwitch(device, "illumination_on", "Illumination"),
            MaxJukeSwitch(device, "music_sync", "Music sync"),
        ]
    )


class MaxJukeSwitch(MaxJukeEntity, SwitchEntity):
    """A boolean the unit reports back."""

    _attr_should_poll = False

    def __init__(self, device: MaxJukeDevice, key: str, name: str) -> None:
        super().__init__(device, key, name)

    @property
    def is_on(self) -> bool | None:
        if not self._device.connected:
            return None
        return bool(self._device.get(self._key))

    async def async_turn_on(self, **kwargs) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set(False)

    async def _set(self, wanted: bool) -> None:
        key = self._key

        if key == "mute":
            # Mute is a toggle on the unit; only send it when we disagree.
            if bool(self._device.get("mute")) == wanted:
                return
            if await self._device.send(
                    protocol.remocon_frame(*protocol.RC_MUTE)):
                self._device.set("mute", wanted)
            return

        if key == "surround":
            if await self._device.send(protocol.surround_set(wanted)):
                self._device.set("surround", wanted)
            return

        if key == "dbass_beat":
            if await self._device.send(protocol.dbass_beat_set(wanted)):
                self._device.set("dbass_beat", wanted)
            return

        if key in ("illumination_on", "music_sync"):
            await self._device.set_illum_option(key, wanted)
            return

        _LOGGER.debug("no handler for switch %s", key)
