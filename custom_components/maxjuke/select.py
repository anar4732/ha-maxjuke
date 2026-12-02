"""Select entities for the MAX Juke integration."""

from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import (
    DOMAIN,
    DJ_EFFECT_OPTIONS,
    ILLUM_COLOR_OPTIONS,
    INPUT_OPTIONS,
    KARAOKE_BGM_OPTIONS,
    KARAOKE_MIC_EQ_OPTIONS,
    KARAOKE_VOCAL_CANCEL_OPTIONS,
    PLAY_MODE_OPTIONS,
)
from .device import MaxJukeDevice
from .entity import MaxJukeEntity

_LOGGER = logging.getLogger(__name__)

EQ_PRESET_OPTIONS = list(protocol.EQ_PRESET_NAMES.values())


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create every select entity for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            MaxJukeSelect(device, "input", "Input", INPUT_OPTIONS),
            MaxJukeSelect(device, "play_mode", "Play mode", PLAY_MODE_OPTIONS),
            MaxJukeSelect(device, "eq_preset", "EQ preset", EQ_PRESET_OPTIONS),
            MaxJukeSelect(device, "dj_effect", "DJ effect", DJ_EFFECT_OPTIONS),
            MaxJukeSelect(
                device, "karaoke_vocal_cancel", "Vocal cancel",
                KARAOKE_VOCAL_CANCEL_OPTIONS),
            MaxJukeSelect(device, "karaoke_bgm", "Karaoke BGM",
                          KARAOKE_BGM_OPTIONS),
            MaxJukeSelect(device, "karaoke_mic_eq", "Mic EQ",
                          KARAOKE_MIC_EQ_OPTIONS),
            MaxJukeSelect(device, "illum_color", "Illumination color",
                          ILLUM_COLOR_OPTIONS),
        ]
    )


class MaxJukeSelect(MaxJukeEntity, SelectEntity):
    """A value the unit stores as one of a fixed set of options."""

    _attr_should_poll = False

    def __init__(self, device: MaxJukeDevice, key: str, name: str,
                 options: list[str]) -> None:
        super().__init__(device, key, name)
        self._attr_options = list(options)

    @property
    def current_option(self) -> str | None:
        value = self._device.get(self._key)
        if value is None:
            return None
        return value if value in self._attr_options else None

    async def async_select_option(self, option: str) -> None:
        if self._key == "input":
            await self._device.set_input(option)
            return
        if self._key == "play_mode":
            await self._device.set_play_mode(option)
            return
        if self._key == "eq_preset":
            await self._device.set_eq_preset(option)
            return
        if self._key == "dj_effect":
            await self._device.set_dj_effect(option)
            return
        if self._key == "illum_color":
            await self._device.set_illum_option("illum_color", option)
            return
        if self._key.startswith("karaoke_"):
            await self._device.set_karaoke(self._key, option)
            return
        _LOGGER.debug("no handler for select %s", self._key)
