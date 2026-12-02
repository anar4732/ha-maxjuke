"""Binary sensor entities for the MAX Juke integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .device import MaxJukeDevice
from .entity import MaxJukeEntity

# key, label, device class (None for a plain on/off)
SPECS: list[tuple[str, str, BinarySensorDeviceClass | None]] = [
    ("charging", "Charging", BinarySensorDeviceClass.BATTERY_CHARGING),
    ("on_ac", "On AC power", BinarySensorDeviceClass.POWER),
    ("jukebox_mode", "Jukebox mode", None),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the read-only binary sensors for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [MaxJukeBinarySensor(device, key, name, device_class)
         for key, name, device_class in SPECS]
    )


class MaxJukeBinarySensor(MaxJukeEntity, BinarySensorEntity):
    """A boolean the unit reports, never written from Home Assistant."""

    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, device: MaxJukeDevice, key: str, name: str,
                 device_class: BinarySensorDeviceClass | None) -> None:
        super().__init__(device, key, name)
        if device_class is not None:
            self._attr_device_class = device_class

    @property
    def is_on(self) -> bool | None:
        if not self._device.connected:
            return None
        return bool(self._device.get(self._key))
