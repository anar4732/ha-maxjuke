"""The MAX Juke integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_ADDRESS,
    CONF_CHANNEL,
    CONF_POLL_INTERVAL,
    CONF_VOLUME_METHOD,
    DEFAULT_CHANNEL,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_VOLUME_METHOD,
    DOMAIN,
)
from .device import MaxJukeDevice

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one speaker from a config entry."""
    options: dict[str, Any] = {**entry.data, **entry.options}
    device = MaxJukeDevice(
        hass,
        address=options[CONF_ADDRESS],
        channel=int(options.get(CONF_CHANNEL, DEFAULT_CHANNEL)),
        volume_method=options.get(CONF_VOLUME_METHOD, DEFAULT_VOLUME_METHOD),
        poll_interval=float(options.get(CONF_POLL_INTERVAL,
                                        DEFAULT_POLL_INTERVAL)),
    )
    device.name = entry.title

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = device

    try:
        device.start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # Setup errors do not run the unload callbacks, so the reader thread
        # and the hass.data slot would both be leaked here.  BaseException
        # because a cancelled setup (HA shutting down) must clean up too.
        await hass.async_add_executor_job(device.stop)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise

    # The device registry entry is created while the speaker is still
    # unidentified, so refresh it once model and firmware are known.
    entry.async_on_unload(
        device.add_listener(
            _make_device_info_refresher(hass, device, options[CONF_ADDRESS])))

    interval = max(1, int(device.poll_interval))

    async def _poll(_now) -> None:
        if device.connected:
            await device.send(device.poll_sequence())

    entry.async_on_unload(
        async_track_time_interval(hass, _poll, timedelta(seconds=interval))
    )
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


def _make_device_info_refresher(hass: HomeAssistant, device: MaxJukeDevice,
                                address: str):
    """Return a listener that keeps the device registry entry up to date."""
    last: tuple[Any, Any] = (None, None)

    def _refresh() -> None:
        nonlocal last
        signature = (device.model_name, device.firmware)
        if signature == last:
            return
        last = signature
        updates: dict[str, Any] = {}
        if device.model_name:
            updates["model"] = device.model_name
        if device.firmware:
            updates["sw_version"] = device.firmware
        if not updates:
            return
        registry = dr.async_get(hass)
        registry_entry = registry.async_get_device(identifiers={(DOMAIN, address)})
        if registry_entry is None:
            return
        registry.async_update_device(registry_entry.id, **updates)

    return _refresh


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        device: MaxJukeDevice = hass.data[DOMAIN].pop(entry.entry_id)
        await hass.async_add_executor_job(device.stop)
    return unloaded
