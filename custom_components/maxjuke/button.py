"""Button entities for the MAX Juke integration."""

from __future__ import annotations

import logging
from collections.abc import Callable

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN
from .device import MaxJukeDevice
from .entity import MaxJukeEntity

_LOGGER = logging.getLogger(__name__)

# key, label, and the frame to send.  Remote-control keystrokes are plain
# cmd 7 payloads, so most buttons are one tuple.
BUTTONS: list[tuple[str, str, Callable[[], bytes]]] = [
    ("power", "Power", lambda: protocol.remocon_frame(*protocol.RC_POWER)),
    ("play_pause", "Play pause",
     lambda: protocol.remocon_frame(*protocol.RC_PLAY_PAUSE)),
    ("stop", "Stop", lambda: protocol.remocon_frame(*protocol.RC_STOP)),
    ("previous", "Previous track",
     lambda: protocol.remocon_frame(*protocol.RC_SKIP_REW)),
    ("next", "Next track",
     lambda: protocol.remocon_frame(*protocol.RC_SKIP_FWD)),
    ("volume_up", "Volume up",
     lambda: protocol.remocon_frame(*protocol.RC_VOLUME_UP)),
    ("volume_down", "Volume down",
     lambda: protocol.remocon_frame(*protocol.RC_VOLUME_DOWN)),
    ("display", "Display", lambda: protocol.remocon_frame(*protocol.RC_DISPLAY)),
    ("dimmer", "Dimmer", lambda: protocol.remocon_frame(*protocol.RC_DIMMER)),
    ("sleep", "Sleep", lambda: protocol.remocon_frame(*protocol.RC_SLEEP)),
    ("setup", "Setup", lambda: protocol.remocon_frame(*protocol.RC_SETUP)),
    ("illum_up", "Illumination brighter",
     lambda: protocol.remocon_frame(*protocol.RC_ILLUM_UP_TMAX)),
    ("illum_down", "Illumination dimmer",
     lambda: protocol.remocon_frame(*protocol.RC_ILLUM_DOWN_TMAX)),
    ("mute_toggle", "Mute",
     lambda: protocol.remocon_frame(*protocol.RC_MUTE)),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create every button entity for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    entities: list[MaxJukeButton] = [
        MaxJukeButton(device, key, name, build)
        for key, name, build in BUTTONS
    ]
    entities.append(KaraokeAllOffButton(device))
    async_add_entities(entities)


class MaxJukeButton(MaxJukeEntity, ButtonEntity):
    """A one-shot remote-control keystroke."""

    _attr_should_poll = False

    def __init__(self, device: MaxJukeDevice, key: str, name: str,
                 build: Callable[[], bytes]) -> None:
        super().__init__(device, key, name)
        self._build = build

    async def async_press(self) -> None:
        # Volume keys go through the volume walk: repeated presses add up and
        # the cmd 40 models get the command they actually understand.
        if self._key == "volume_up":
            await self._device.step_volume(1)
            return
        if self._key == "volume_down":
            await self._device.step_volume(-1)
            return
        sent = await self._device.send(self._build())
        if sent and self._key == "mute_toggle":
            self._device.set("mute", not bool(self._device.get("mute")))


class KaraokeAllOffButton(MaxJukeEntity, ButtonEntity):
    """Turn every karaoke effect off in one press."""

    _attr_should_poll = False
    _attr_name = "Karaoke all effects off"

    def __init__(self, device: MaxJukeDevice) -> None:
        MaxJukeEntity.__init__(self, device, "karaoke_all_off",
                               "Karaoke all effects off")

    async def async_press(self) -> None:
        await self._device.set_karaoke("karaoke_all_off", None)
