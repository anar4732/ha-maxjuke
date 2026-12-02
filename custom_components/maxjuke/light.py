"""Light entity for the MAX Juke illumination."""

from __future__ import annotations

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .device import MaxJukeDevice
from .entity import MaxJukeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the illumination light for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([MaxJukeLight(device)])


class MaxJukeLight(MaxJukeEntity, LightEntity):
    """The speaker's illumination as one RGB light."""

    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, device: MaxJukeDevice) -> None:
        super().__init__(device, "illumination", "Illumination")

    @property
    def is_on(self) -> bool | None:
        """Read the flag the unit reports, not the value we last sent, so the
        physical remote and the illumination switch stay in sync."""
        if not self._device.connected:
            return None
        return bool(self._device.get("illumination_on"))

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        state = self._device.get("illumination") or {}
        color = state.get("rgb_color") or [255, 255, 255]
        return tuple(int(channel) for channel in color)  # type: ignore[return-value]

    @property
    def brightness(self) -> int | None:
        """The unit has no brightness field, so the device scales the colour
        it sends.  The value shown is the one last asked for."""
        state = self._device.get("illumination") or {}
        return int(state.get("brightness", 255))

    async def async_turn_on(self, **kwargs) -> None:
        payload = {"state": "ON"}
        if ATTR_RGB_COLOR in kwargs:
            payload["rgb_color"] = list(kwargs[ATTR_RGB_COLOR])
        else:
            payload["rgb_color"] = list(self.rgb_color or (255, 255, 255))
        payload["brightness"] = int(
            kwargs.get(ATTR_BRIGHTNESS, self.brightness or 255))
        await self._device.set_illumination(payload)

    async def async_turn_off(self, **kwargs) -> None:
        await self._device.set_illumination({"state": "OFF"})
