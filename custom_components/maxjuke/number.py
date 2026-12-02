"""Number entities for the MAX Juke integration."""

from __future__ import annotations

import logging

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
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
    """Create every number entity for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            MaxJukeNumber(device, "volume", "Volume", 0, 50, "slider"),
            MaxJukeNumber(device, "bass", "Bass", -4, 4, "slider", "dB"),
            MaxJukeNumber(device, "mid", "Mid", -4, 4, "slider", "dB"),
            MaxJukeNumber(device, "treble", "Treble", -4, 4, "slider", "dB"),
            MaxJukeNumber(device, "dbass", "D.Bass", 0, 6, "slider"),
            MaxJukeNumber(device, "dj_level", "DJ effect level", 0, 24, "slider"),
            MaxJukeNumber(device, "karaoke_echo", "Karaoke echo", 0, 4, "box"),
            MaxJukeNumber(device, "karaoke_key", "Karaoke key", -6, 6, "box", "st"),
            MaxJukeNumber(device, "karaoke_tempo", "Karaoke tempo", -2, 2, "box"),
            MaxJukeNumber(device, "illum_pattern", "Illumination pattern", 1, 10, "box"),
        ]
    )


class MaxJukeNumber(MaxJukeEntity, NumberEntity):
    """A single writable value the unit reports back."""

    _attr_should_poll = False

    def __init__(
        self,
        device: MaxJukeDevice,
        key: str,
        name: str,
        minimum: float,
        maximum: float,
        mode: str = "box",
        unit: str | None = None,
        device_class: NumberDeviceClass | None = None,
        entity_category: EntityCategory | None = None,
    ) -> None:
        super().__init__(device, key, name)
        self._attr_native_min_value = minimum
        self._attr_native_max_value = maximum
        self._attr_native_step = 1
        self._attr_mode = NumberMode.SLIDER if mode == "slider" else NumberMode.BOX
        if unit is not None:
            self._attr_native_unit_of_measurement = unit
        if device_class is not None:
            self._attr_device_class = device_class
        if entity_category is not None:
            self._attr_entity_category = entity_category

    @property
    def native_max_value(self) -> float:
        # The level step is 0..9 for most DJ effects and a 24 semitone span
        # for pitch shifter and harmonizer.
        if self._key == "dj_level":
            wide = self._device.get("dj_effect") in ("pitch shifter",
                                                     "harmonizer")
            return float(protocol.DJ_SEMITONE_MAX if wide
                         else protocol.DJ_LEVEL_MAX)
        return super().native_max_value

    @property
    def native_value(self) -> float | None:
        value = self._device.get(self._key)
        if value is None:
            return None
        return float(value)

    async def async_set_native_value(self, value: float) -> None:
        level = int(value)
        if self._key in ("bass", "mid", "treble"):
            # The unit stores 0..8 with 4 at 0 dB.
            await self._device.set_eq_band(self._key, level + 4)
            return
        if self._key == "volume":
            await self._device.set_volume(level)
            return
        if self._key == "dj_level":
            await self._device.set_dj_level(level)
            return
        if self._key.startswith("karaoke_"):
            await self._device.set_karaoke(self._key, level)
            return
        if self._key == "illum_pattern":
            await self._device.set_illum_option("illum_pattern", level)
            return
        if self._key == "dbass":
            await self._device.set_dbass(level)
            return
        _LOGGER.debug("no handler for number %s", self._key)
