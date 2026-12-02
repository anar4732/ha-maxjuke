"""Sensor entities for the MAX Juke integration."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .device import MaxJukeDevice
from .entity import MaxJukeEntity

# key, label, and the optional sensor metadata
SPECS: list[tuple[str, str, dict]] = [
    ("play_state", "Play state", {"icon": "mdi:play-pause"}),
    ("media_title", "Now playing", {"icon": "mdi:music"}),
    ("battery", "Battery", {
        "device_class": SensorDeviceClass.BATTERY,
        "state_class": SensorStateClass.MEASUREMENT,
        "unit": PERCENTAGE,
    }),
    ("firmware", "Firmware",
     {"entity_category": EntityCategory.DIAGNOSTIC}),
    ("mode", "Operation mode", {
        "icon": "mdi:information-outline",
        "entity_category": EntityCategory.DIAGNOSTIC,
    }),
    ("selector", "Input id",
     {"entity_category": EntityCategory.DIAGNOSTIC}),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create every read-only sensor for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [MaxJukeSensor(device, key, name, **kwargs)
         for key, name, kwargs in SPECS]
    )


class MaxJukeSensor(MaxJukeEntity, SensorEntity):
    """A value the unit reports, never written from Home Assistant."""

    _attr_should_poll = False

    def __init__(self, device: MaxJukeDevice, key: str, name: str,
                 icon: str | None = None,
                 device_class: SensorDeviceClass | None = None,
                 state_class: SensorStateClass | None = None,
                 unit: str | None = None,
                 entity_category: EntityCategory | None = None) -> None:
        super().__init__(device, key, name)
        if icon is not None:
            self._attr_icon = icon
        if device_class is not None:
            self._attr_device_class = device_class
        if state_class is not None:
            self._attr_state_class = state_class
        if unit is not None:
            self._attr_native_unit_of_measurement = unit
        if entity_category is not None:
            self._attr_entity_category = entity_category

    @property
    def native_value(self):
        value = self._device.get(self._key)
        if value is None:
            return None
        if isinstance(value, bool):
            return "ON" if value else "OFF"
        # An empty string would render as a blank state rather than "unknown".
        if isinstance(value, str):
            return value or None
        return value
