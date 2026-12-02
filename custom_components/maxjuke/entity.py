"""Base entity for the MAX Juke integration."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, MANUFACTURER
from .device import MaxJukeDevice


class MaxJukeEntity(Entity):
    """Every entity points at the shared device object and follows its state."""

    _attr_should_poll = False
    # Entity ids become ``number.<device>_volume`` instead of a bare
    # ``number.volume`` that collides with every other integration.
    _attr_has_entity_name = True

    def __init__(self, device: MaxJukeDevice, key: str,
                 name: str | None) -> None:
        self._device = device
        self._key = key
        self._attr_name = name
        self._attr_unique_id = f"{device.address.replace(':', '').lower()}_{key}"
        self._remove_listener: Callable[[], None] | None = None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._device.address)},
            connections={("bluetooth", self._device.address)},
            manufacturer=MANUFACTURER,
            name=self._device.name,
            model=self._device.model_name or "MAX Juke",
            sw_version=self._device.firmware,
        )

    @property
    def available(self) -> bool:
        return self._device.connected

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._remove_listener is not None:
            self._remove_listener()
        self._remove_listener = self._device.add_listener(
            self._handle_device_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        await super().async_will_remove_from_hass()

    def _handle_device_update(self) -> None:
        """Called on the event loop, so the state write is safe here."""
        self.async_write_ha_state()
