"""Media player entity for the MAX Juke integration."""

from __future__ import annotations

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN, INPUT_OPTIONS
from .device import MaxJukeDevice
from .entity import MaxJukeEntity


def _feature(mask: int, *names: str) -> int:
    """OR in features that only exist in newer Home Assistant versions."""
    for name in names:
        mask |= getattr(MediaPlayerEntityFeature, name, 0)
    return mask


SUPPORTED_FEATURES = _feature(
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.SELECT_SOUND_MODE,
    "PLAY_PAUSE",
    # TURN_ON / TURN_OFF are deliberately left out: the unit only has a power
    # *toggle*, and both handlers would send it, so pressing "turn on" on a
    # speaker that is already playing would switch it off.
)

STATES = {
    "PLAYING": MediaPlayerState.PLAYING,
    "PAUSED": MediaPlayerState.PAUSED,
    "IDLE": MediaPlayerState.IDLE,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the media player for this speaker."""
    device: MaxJukeDevice = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([MaxJukeMediaPlayer(device)])


class MaxJukeMediaPlayer(MaxJukeEntity, MediaPlayerEntity):
    """The speaker as one media control card."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = SUPPORTED_FEATURES
    _attr_source_list = list(INPUT_OPTIONS)
    _attr_sound_mode_list = list(protocol.EQ_PRESET_NAMES.values())

    def __init__(self, device: MaxJukeDevice) -> None:
        # No name: the main entity of the device carries the device's name.
        super().__init__(device, "media_player", None)

    @property
    def state(self) -> MediaPlayerState | None:
        if not self._device.connected:
            return None
        return STATES.get(self._device.get("play_state", "IDLE"),
                          MediaPlayerState.IDLE)

    @property
    def volume_level(self) -> float | None:
        volume = self._device.get("volume")
        if volume is None:
            return None
        return round(int(volume) / 50, 3)

    @property
    def is_volume_muted(self) -> bool | None:
        if not self._device.connected:
            return None
        return bool(self._device.get("mute"))

    @property
    def source(self) -> str | None:
        return self._device.get("input")

    @property
    def sound_mode(self) -> str | None:
        return self._device.get("eq_preset")

    @property
    def media_title(self) -> str | None:
        title = self._device.get("media_title")
        return title or None

    @property
    def icon(self) -> str:
        return "mdi:speaker"

    # ------------------------------------------------------------------ #
    # commands
    # ------------------------------------------------------------------ #
    async def async_media_play(self) -> None:
        # The unit only has a toggle, so pressing play while it already plays
        # would pause it.  Only send when we believe it is not playing.
        if self.state != MediaPlayerState.PLAYING:
            await self._device.send(protocol.remocon_frame(*protocol.RC_PLAY_PAUSE))

    async def async_media_pause(self) -> None:
        if self.state == MediaPlayerState.PLAYING:
            await self._device.send(protocol.remocon_frame(*protocol.RC_PLAY_PAUSE))

    async def async_media_play_pause(self) -> None:
        await self._device.send(protocol.remocon_frame(*protocol.RC_PLAY_PAUSE))

    async def async_media_stop(self) -> None:
        await self._device.send(protocol.remocon_frame(*protocol.RC_STOP))

    async def async_media_next_track(self) -> None:
        await self._device.send(protocol.remocon_frame(*protocol.RC_SKIP_FWD))

    async def async_media_previous_track(self) -> None:
        await self._device.send(protocol.remocon_frame(*protocol.RC_SKIP_REW))

    async def async_volume_up(self) -> None:
        await self._device.step_volume(1)

    async def async_volume_down(self) -> None:
        await self._device.step_volume(-1)

    async def async_set_volume_level(self, volume: float) -> None:
        await self._device.set_volume(round(volume * 50))

    async def async_mute_volume(self, mute: bool) -> None:
        current = bool(self._device.get("mute"))
        if current != mute and await self._device.send(
                protocol.remocon_frame(*protocol.RC_MUTE)):
            self._device.set("mute", mute)

    async def async_select_source(self, source: str) -> None:
        await self._device.set_input(source)

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        await self._device.set_eq_preset(sound_mode)
