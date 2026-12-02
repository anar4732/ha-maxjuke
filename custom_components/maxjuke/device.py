"""Device layer for the MAX Juke integration.

Owns one RFCOMM link to the speaker, mirrors the app's start-up sequence and
turns inbound frames into state updates.  Everything in here is deliberately
free of Home Assistant imports apart from the two ``hass`` calls it needs, so
the same object can be driven by a test double.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from . import protocol
from .const import (
    MODEL_NAMES,
    NEW_BT_MODULE_MODELS,
    PLAY_MODE_PAIRS,
    remocon_type,
)
from .rfcomm import Aborted, TransportError, create_transport

_LOGGER = logging.getLogger(__name__)

FRAME_GAP = 0.06          # seconds between frames of one burst
READ_TIMEOUT = 1.0
RECONNECT_DELAY = 5.0     # wait after a link loss before trying again
# A background connect scans the known channels, one silent channel costs this
# much before the next one is tried.
CONNECT_TIMEOUT = 2.0
# How long a send burst may wait for the link before giving up.
SEND_GUARD_TIMEOUT = 10.0

# Volume walk.  The application never jumps: it sends one +/-1 step every 60 ms
# (the cmd 40 models included, with the stepped value) and re-reads the sound
# set once it is done.  We do the same, then wait for in-flight pushes to drain
# before trusting a read.
VOLUME_STEP_GAP = 0.06
VOLUME_SETTLE = 0.7
VOLUME_READ_TIMEOUT = 3.0
VOLUME_RETRIES = 2
VOLUME_MAX_STEPS = 120
# A change made through a keystroke is only visible after the unit applied it.
REFRESH_DELAY = 0.5
# cmd 25 normally waits for the whole start-up burst.  A model that never
# answers one of the reads (cmd 13 on non-jukebox units, for instance) would
# otherwise never get any push, so register anyway after this long.
REGISTER_FALLBACK = 4.0

# Every reply the start-up burst expects.  Notification registration waits for
# this set because cmd 25 snapshots the values it is given.
STARTUP_RESPONSES = frozenset({
    protocol.RES_DEVICE_STATUS,
    protocol.RES_JBBT_DEVICE_TYPE,
    protocol.RES_GENERAL_STATUS,
    protocol.RES_GET_MAIN_UNIT_SETTING,
    protocol.RES_SOUNDSET,
    protocol.RES_DJ_EFFECT,
    protocol.RES_KARAOKE_EFFECT,
    protocol.RES_BATTERY_STATUS,
})


class MaxJukeDevice:
    """One connected speaker."""

    def __init__(self, hass: Any, address: str, channel: int = 0,
                 volume_method: str = "auto",
                 poll_interval: float = 10.0) -> None:
        self.hass = hass
        self.address = address
        self.channel = channel
        self.volume_method = volume_method
        self.poll_interval = poll_interval

        self.name = "MAX Juke"
        self.model_id: int | None = None
        self.region: int = 0
        self.model_name: str | None = None
        self.firmware: str | None = None
        self.connected = False
        self.should_poll = True
        # Input change we asked for, kept so a rejected cmd 18 can fall back to
        # the cmd 7 keystroke this model's remote would have used.
        self._pending_input: tuple[str, int] | None = None

        self.state: dict[str, Any] = {
            "volume": None,
            "mute": False,
            "selector": None,
            "input": None,
            "play_mode": "Normal",
            "play_state": "IDLE",
            "media_title": "",
            "bass": None,
            "mid": None,
            "treble": None,
            "eq_preset": None,
            "dbass": None,
            "surround": False,
            "dbass_beat": False,
            "dj_effect": "off",
            "dj_level": 0,
            "karaoke_echo": 0,
            "karaoke_key": 0,
            "karaoke_tempo": 0,
            "karaoke_vocal_cancel": "off",
            "karaoke_bgm": "off",
            "karaoke_mic_eq": "singing",
            "illumination": {"state": "OFF", "color_mode": "rgb",
                             "brightness": 255, "rgb_color": [255, 255, 255]},
            "illumination_on": False,
            "music_sync": False,
            "illum_color": "off",
            "illum_pattern": 1,
            "battery": None,
            "charging": False,
            "on_ac": False,
            "jukebox_mode": False,
            "mode": None,
        }

        self._transport = None
        self._decoder = protocol.FrameDecoder()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # _send_guard serialises whole bursts inside the executor, so a burst
        # never interleaves with another one.  _send_lock guards the
        # read-before-write follow-up queue, _close_lock the transport swap.
        self._send_lock = threading.Lock()
        self._send_guard = threading.Lock()
        self._close_lock = threading.Lock()
        self._pending: dict[int, list[bytes]] = {}
        self._listeners: list[Callable[[], None]] = []
        self._loop = hass.loop
        self._notifications_registered = False
        self._startup_replies: set[int] = set()
        # Volume: the value the unit really has (as far as we know) versus the
        # value the user asked for.  While a walk runs, reports from the unit
        # are ignored so they cannot drag the slider back.
        self._volume_actual: int | None = None
        self._volume_target: int | None = None
        self._volume_busy = False
        self._volume_task: asyncio.Task | None = None
        self._volume_read: asyncio.Future | None = None
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._found_channel = 0
        self._connect_warned = False

    # ------------------------------------------------------------------ #
    # listeners
    # ------------------------------------------------------------------ #
    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def _remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _remove

    def _notify(self) -> None:
        """Wake the entities watching this device.

        ``set()`` runs both on the event loop (inbound frames, commands) and on
        the reader thread (connect / link loss), while entities answer with
        ``async_write_ha_state()``, which is only legal on the loop.  Hop over
        when we are not already there.
        """
        try:
            on_loop = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            on_loop = False
        if on_loop:
            self._dispatch()
            return
        try:
            self._loop.call_soon_threadsafe(self._dispatch)
        except RuntimeError:
            _LOGGER.debug("event loop is gone, state update dropped")

    def _dispatch(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # noqa: BLE001 - one bad entity must not kill the link
                _LOGGER.exception("listener failed")

    def set(self, key: str, value: Any) -> None:
        """Update one state value and wake the entities watching it."""
        if value is None or self.state.get(key) == value:
            return
        self.state[key] = value
        self._notify()

    def get(self, key: str, default: Any = None) -> Any:
        return self.state.get(key, default)

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        old = self._thread
        if old and old.is_alive():
            if not self._stop.is_set():
                return              # already running
            # stop() left a reader behind; wait for it before starting another,
            # otherwise two threads would fight over one socket.
            old.join(timeout=5.0)
            if old.is_alive():
                _LOGGER.warning("previous reader thread did not finish in time")
                return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="maxjuke-spp",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Tear the link down.  Safe to call from any thread."""
        self._stop.set()
        try:
            self._loop.call_soon_threadsafe(self._cancel_async)
        except RuntimeError:
            pass                    # loop already closed, nothing to cancel
        thread = self._thread
        if thread and thread.is_alive():
            # Let the reader leave recv()/connect() before anything is closed,
            # so we never pull a file descriptor out from under a select().
            thread.join(timeout=5.0)
        self._close_transport()
        self._set_connected(False)

    def _cancel_async(self) -> None:
        """Runs on the loop: drop the volume walk and every pending timer."""
        for handle in self._timers.values():
            handle.cancel()
        self._timers.clear()
        task = self._volume_task
        if task is not None and not task.done():
            task.cancel()

    def _call_later(self, key: str, delay: float,
                    func: Callable[[], None]) -> None:
        """Run ``func`` on the loop after ``delay``; a newer call with the same
        key replaces the older one, so a burst of changes costs one refresh."""
        old = self._timers.pop(key, None)
        if old is not None:
            old.cancel()

        def _fire() -> None:
            self._timers.pop(key, None)
            if not self._stop.is_set():
                func()

        self._timers[key] = self._loop.call_later(delay, _fire)

    def _refresh_later(self, key: str, *frames: bytes,
                       delay: float = REFRESH_DELAY) -> None:
        """Re-read state shortly after a keystroke, so the entity shows what
        the unit really did instead of waiting for the next poll."""
        self._call_later(
            key, delay,
            lambda: self.hass.async_create_task(self.send(list(frames))))

    def _set_connected(self, value: bool) -> None:
        if self.connected == value:
            return
        self.connected = value
        self._notify()

    def _run(self) -> None:
        """Reader thread: reconnect loop plus frame dispatch into the loop.

        Nothing is allowed to escape: a stray exception would silently kill the
        reader and leave the entities "available" but deaf until a reload.
        """
        try:
            while not self._stop.is_set():
                if self._transport is None and not self._open_link():
                    self._stop.wait(RECONNECT_DELAY)
                    continue

                transport = self._transport
                if transport is None:
                    continue          # stop() won the race
                try:
                    chunk = transport.recv(1024, timeout=READ_TIMEOUT)
                except TransportError as exc:
                    _LOGGER.warning("link lost: %s", exc)
                    self._drop_link()
                    continue
                except Exception:  # noqa: BLE001 - a dead reader must restart
                    _LOGGER.exception("reader failed, reconnecting")
                    self._drop_link()
                    continue
                if not chunk:
                    continue
                try:
                    frames = self._decoder.feed(chunk)
                except Exception:  # noqa: BLE001 - a dead decoder must restart
                    _LOGGER.exception("decoder failed, reconnecting")
                    self._drop_link()
                    continue
                if frames:
                    try:
                        self._loop.call_soon_threadsafe(self._handle_frames, frames)
                    except RuntimeError:
                        break           # event loop is shutting down
        finally:
            self._close_transport()
            self._set_connected(False)

    def _open_link(self) -> bool:
        """Connect and announce it.  Returns False when nothing came up."""
        # A scan costs up to 30 s per attempt.  Once a channel worked it is the
        # speaker's SDP channel for good, so reconnects go straight to it.
        wanted = self.channel or self._found_channel
        try:
            _LOGGER.log(logging.DEBUG if self._connect_warned else logging.INFO,
                        "connecting RFCOMM to %s (channel %s)", self.address,
                        wanted or "auto")
            self._transport = create_transport(
                self.address, wanted,
                connect_timeout=CONNECT_TIMEOUT,
                # A scan across 16 channels can take a while; let stop() cut it
                # short instead of leaving a zombie thread behind.
                should_stop=self._stop.is_set)
        except Aborted:
            # stop() cancelled the scan: expected during shutdown, not a fault.
            _LOGGER.debug("connect scan abandoned")
            self._set_connected(False)
            return False
        except TransportError as exc:
            # A powered-off speaker fails every 5 to 35 seconds: say so once.
            level = logging.DEBUG if self._connect_warned else logging.WARNING
            _LOGGER.log(level, "RFCOMM connect failed: %s", exc)
            self._connect_warned = True
            self._set_connected(False)
            return False
        self._connect_warned = False
        if not self.channel:
            self._found_channel = int(getattr(self._transport, "channel", 0) or 0)
        if self._stop.is_set():
            # stop() ran while we were connecting: do not resurrect the link.
            self._close_transport()
            return False
        self._set_connected(True)
        try:
            self._loop.call_soon_threadsafe(self._on_connected)
        except RuntimeError:
            self._close_transport()
            self._set_connected(False)
            return False
        return True

    def _drop_link(self) -> None:
        """A live link went away: close it, mark unavailable, back off."""
        self._close_transport()
        self._set_connected(False)
        self._stop.wait(RECONNECT_DELAY)

    def _close_transport(self) -> None:
        """Close the current socket and forget everything that belonged to it."""
        with self._close_lock:
            transport, self._transport = self._transport, None
        if transport is not None:
            try:
                transport.close()
            except Exception:  # noqa: BLE001
                pass
        # Follow-up frames were queued against the old link's replies; a
        # half-received frame would also prefix the next stream.
        with self._send_lock:
            self._pending.clear()
        self._decoder = protocol.FrameDecoder()

    # ------------------------------------------------------------------ #
    # sending
    # ------------------------------------------------------------------ #
    async def send(self, frames: list[bytes] | bytes) -> bool:
        """Send one or more frames; True only when all of them went out."""
        if isinstance(frames, (bytes, bytearray)):
            frames = [bytes(frames)]
        if not frames:
            return False
        # No lock around the burst: _send_guard inside the executor already
        # serialises bursts, and holding a loop-side lock for seconds would
        # stall every other command behind a long volume walk.
        return bool(await self.hass.async_add_executor_job(
            self._send_blocking, frames))

    def _send_blocking(self, frames: list[bytes]) -> bool:
        # Bounded wait: a burst holds the guard for its whole duration, and a
        # queue of commands waiting on a slow link must not fill the executor.
        if not self._send_guard.acquire(timeout=SEND_GUARD_TIMEOUT):
            _LOGGER.debug("dropping %d frame(s), send is busy", len(frames))
            return False
        try:
            transport = self._transport
            if transport is None or not self.connected:
                _LOGGER.debug("dropping %d frame(s), link is down", len(frames))
                return False
            for index, frame in enumerate(frames):
                if self._stop.is_set():
                    return False
                try:
                    transport.send(frame)
                except (TransportError, OSError) as exc:
                    _LOGGER.warning("send failed: %s", exc)
                    return False
                if index + 1 < len(frames):
                    time.sleep(FRAME_GAP)
            return True
        finally:
            self._send_guard.release()

    async def send_after_get(self, command: int, *frames: bytes) -> bool:
        """Queue ``frames`` to follow the reply of ``command``.

        The application always reads a value before it changes it and the unit
        appears to expect the same order, so the keystrokes only go out once
        the matching response arrived.  Each frame stays a frame of its own, so
        the burst keeps its gap between them.
        """
        with self._send_lock:
            self._pending.setdefault(command, []).extend(frames)
        if await self.send(protocol.build_frame(command)):
            return True
        with self._send_lock:
            queue = self._pending.get(command)
            if queue is not None:
                for frame in frames:
                    if frame in queue:
                        queue.remove(frame)
        return False

    async def _send_queued(self, request: int, frames: list[bytes]) -> None:
        """Release a read-before-write follow-up, then read the value again:
        the first reply carried the state from before the keystroke."""
        if await self.send(frames):
            self._refresh_later(f"get{request}", protocol.build_frame(request))

    # ------------------------------------------------------------------ #
    # inbound
    # ------------------------------------------------------------------ #
    def _on_connected(self) -> None:
        """Runs on the event loop right after the socket came up."""
        self._notifications_registered = False
        self._startup_replies.clear()
        # What we knew about the volume belongs to the old link.
        self._volume_actual = None
        self.hass.async_create_task(self.send(self.startup_sequence()))
        self._call_later("register", REGISTER_FALLBACK, self._register_fallback)

    def _register_notifications(self) -> None:
        self._notifications_registered = True
        self.hass.async_create_task(
            self.send(self.register_for_notifications()))

    def _register_fallback(self) -> None:
        """Register even though a start-up reply is missing, as long as the
        replies that carry volume and selector did arrive."""
        if self._notifications_registered or not self.connected:
            return
        have_state = (protocol.RES_GENERAL_STATUS in self._startup_replies
                      or protocol.RES_GET_MAIN_UNIT_SETTING
                      in self._startup_replies)
        if have_state:
            _LOGGER.debug("start-up replies missing %s, registering anyway",
                          sorted(STARTUP_RESPONSES - self._startup_replies))
            self._register_notifications()
        else:
            self._call_later("register", REGISTER_FALLBACK,
                             self._register_fallback)

    def startup_sequence(self) -> list[bytes]:
        """Mirror MainActivity / DeviceListFragment's start-up order."""
        return [
            protocol.get_device_status(),
            protocol.get_jbbt_device_type(),
            protocol.get_general_status(),
            protocol.get_main_unit_setting(protocol.GET_SETTING_BASIC),
            protocol.get_main_unit_setting(protocol.GET_SETTING_ILLUM),
            protocol.get_soundset(),
            protocol.get_dj_effect(),
            protocol.get_karaoke_effect(),
            protocol.get_battery_status(),
        ]

    def register_for_notifications(self) -> list[bytes]:
        """cmd 25 + 32 + 43 + 41: the unit only pushes what it was told about."""
        selector = int(self.get("selector") or 0)
        volume = int(self.get("volume") or 0)
        return [
            protocol.set_event_status(0, volume, selector, 0, 0),
            protocol.notify_latest_condition_start(),
            protocol.notify_command_on_off(protocol.NOTIFY_CATEGORY_ILLUM, True),
            protocol.notify_command_on_off(protocol.NOTIFY_CATEGORY_DEVICE, True),
            protocol.set_battery_notify(True),
        ]

    def poll_sequence(self) -> list[bytes]:
        frames = [
            protocol.get_general_status(),
            protocol.get_soundset(),
            protocol.get_battery_status(),
            protocol.get_main_unit_setting(protocol.GET_SETTING_BASIC),
            protocol.get_main_unit_setting(protocol.GET_SETTING_ILLUM),
            # Effect state is otherwise only read once at start-up, so remote
            # and application changes would never show up here.
            protocol.get_dj_effect(),
            protocol.get_karaoke_effect(),
        ]
        if not self._notifications_registered:
            # One lost start-up reply would disable every push until the link
            # is dropped, and cmd 1 / 13 are not part of this poll - so ask
            # again for whatever is still missing.
            for response in sorted(STARTUP_RESPONSES - self._startup_replies):
                request = protocol.RESPONSE_TO_REQUEST.get(response)
                if request == protocol.CMD_GET_MAIN_UNIT_SETTING:
                    frames.append(protocol.get_main_unit_setting(
                        protocol.GET_SETTING_BASIC))
                elif request is not None:
                    frames.append(protocol.build_frame(request))
        return frames

    def _handle_frames(self, frames: list[bytes]) -> None:
        """Runs on the event loop.  Each frame releases only its own
        follow-up, so an unrelated push cannot fire a queued keystroke."""
        for frame in frames:
            try:
                self._handle_frame(frame)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("failed to handle %s", protocol.describe(frame))

    def _handle_frame(self, frame: bytes) -> None:
        command = protocol.frame_command(frame)
        _LOGGER.debug("rx %s", protocol.describe(frame))
        try:
            self._dispatch_frame(command, frame)
        finally:
            # These have to survive a parser blowing up: a queued keystroke
            # would otherwise wait for the next reply, and pushes would never
            # register because one start-up reply never got counted.
            self._after_frame(command)

    def _after_frame(self, command: int) -> None:
        # cmd 25 records the last known values, and the unit only pushes cmd
        # 159 for fields it was given - so wait until the whole start-up burst
        # has been answered, otherwise volume and selector are still zero.
        self._startup_replies.add(command)
        if (not self._notifications_registered
                and STARTUP_RESPONSES <= self._startup_replies):
            self._register_notifications()

        # Release a queued follow-up, but only the one this reply answers.
        request = protocol.RESPONSE_TO_REQUEST.get(command)
        with self._send_lock:
            if command == protocol.RES_ERROR_MSG:
                # The read failed, so the queued keystroke must not go out.
                self._pending.clear()
                queued: list[bytes] = []
            else:
                queued = self._pending.pop(request, [])
        if queued and request is not None:
            self.hass.async_create_task(self._send_queued(request, queued))

    def _dispatch_frame(self, command: int, frame: bytes) -> None:
        if command == protocol.RES_DEVICE_STATUS:
            self._on_device_status(frame)
        elif command == protocol.RES_JBBT_DEVICE_TYPE:
            value = protocol.parse_jbbt_device_type(frame)
            if value is not None:
                self.set("mode", protocol.JBBT_NAMES.get(value, str(value)))
                self.set("jukebox_mode", value == protocol.JBBT_GUEST)
        elif command == protocol.RES_GENERAL_STATUS:
            self._apply_play_state(protocol.parse_general_status(frame))
        elif command == protocol.NOTIFY_LATEST_CONDITION:
            self._apply_play_state(protocol.parse_latest_condition(frame))
        elif command in (protocol.RES_GET_MAIN_UNIT_SETTING,
                         protocol.NOTIFY_MAIN_UNIT_SETTING):
            self._on_main_unit_setting(frame)
        elif command == protocol.RES_SOUNDSET:
            self._on_soundset(frame)
        elif command == protocol.RES_DJ_EFFECT:
            self._on_dj_effect(frame)
        elif command == protocol.RES_KARAOKE_EFFECT:
            self._on_karaoke_effect(frame)
        elif command in (protocol.RES_BATTERY_STATUS,
                         protocol.NOTIFY_BATTERY_STATUS):
            self._on_battery(frame)
        elif command == protocol.RES_ILLUM_PARAM:
            if protocol.frame_payload(frame)[:1] == b"\x01":
                _LOGGER.warning("the unit refused the illumination command")
        elif command == protocol.RES_SELECTOR_CHANGE:
            self._on_selector_change(frame)
        elif command == protocol.RES_CUSTOM_COMMAND:
            if protocol.u8(protocol.frame_payload(frame), 0) == protocol.CUSTOM_BUSY:
                if self._volume_busy:
                    # The walk reads the real value when it is done and walks
                    # again if this step was lost.
                    _LOGGER.debug("the unit rejected a volume step")
                else:
                    _LOGGER.info("the unit rejected the volume set, re-reading")
                    self.hass.async_create_task(
                        self.send(protocol.get_soundset()))
        elif command not in {
            protocol.RES_ERROR_MSG, protocol.RES_FTP_START_ERROR_MSG,
            protocol.RES_MEMORY_SIZE, protocol.RES_EVENT_STATUS,
            protocol.RES_NOTIFY_COMMAND_ON_OFF,
            protocol.RES_NOTIFY_BATTERY_STAT_ON_OFF,
            protocol.RES_SET_MAIN_UNIT_SETTING,
        }:
            _LOGGER.debug("unhandled response %s", protocol.describe(frame))

    # ------------------------------------------------------------------ #
    # state decoding
    # ------------------------------------------------------------------ #
    def _on_device_status(self, frame: bytes) -> None:
        status = protocol.parse_device_status(frame)
        if status is None:
            return
        self.model_id = status.model_id
        self.region = status.region
        self.model_name = MODEL_NAMES.get(status.model_id,
                                          f"Model {status.model_id}")
        if status.selector:
            self._set_selector(status.selector)
        _LOGGER.info("device model id %s (%s), region %s", status.model_id,
                     self.model_name, status.region)

    def _on_main_unit_setting(self, frame: bytes) -> None:
        parsed = protocol.parse_main_unit_setting(frame)
        if isinstance(parsed, protocol.MainUnitSettings):
            self.firmware = parsed.firmware
            self.set("firmware", parsed.firmware)
            self.set("mute", parsed.mute)
            self._set_selector(parsed.selector)
            self._set_volume(parsed.volume)
        elif isinstance(parsed, protocol.IllumSettings):
            self.set("illumination_on", parsed.on)
            self.set("music_sync", parsed.music_sync)
            self.set("illum_pattern", parsed.pattern or 1)

    def _on_soundset(self, frame: bytes) -> None:
        sound = protocol.parse_soundset(frame)
        if sound is None:
            return
        pending = self._volume_read
        if pending is not None and not pending.done():
            pending.set_result(max(0, min(50, sound.volume)))
        self._set_volume(sound.volume)
        self.set("bass", sound.bass_db)
        self.set("mid", sound.mid_db)
        self.set("treble", sound.treble_db)
        self.set("eq_preset", sound.preset_name)
        self.set("dbass", sound.dbass)
        self.set("surround", bool(sound.surround))
        self.set("dbass_beat", bool(sound.dbass_beat))

    def _on_dj_effect(self, frame: bytes) -> None:
        state = protocol.parse_dj_effect(frame)
        if state is None:
            return
        if not state.supported:
            _LOGGER.debug("DJ effects are not supported by this model")
            return
        self.set("dj_effect", state.active_name)
        effect = state.active_effect
        if effect != protocol.DJ_EFFECT_NONE:
            self.set("dj_level", state.level(effect))

    def _on_karaoke_effect(self, frame: bytes) -> None:
        state = protocol.parse_karaoke_effect(frame)
        if state is None:
            return
        if not state.supported:
            _LOGGER.debug("karaoke is not supported by this model")
            return
        self.set("karaoke_echo", state.echo)
        self.set("karaoke_key", state.key_semitones)
        self.set("karaoke_tempo", state.tempo_steps)
        self.set("karaoke_vocal_cancel",
                 protocol.KARAOKE_VOCAL_CANCEL_NAMES.get(state.vocal_cancel, "off"))
        self.set("karaoke_bgm",
                 ["off", "BGM 1", "BGM 2", "BGM 3"][state.bgm]
                 if 0 <= state.bgm < 4 else "off")
        self.set("karaoke_mic_eq",
                 protocol.KARAOKE_MIC_EQ_NAMES.get(state.mic_eq, "singing"))

    def _on_battery(self, frame: bytes) -> None:
        battery = protocol.parse_battery(frame)
        if battery is None:
            return
        self.set("battery", battery.percent)
        self.set("charging", battery.charging)
        self.set("on_ac", battery.on_ac)
        if battery.error:
            _LOGGER.warning("battery reports error %s", battery.error)

    def _apply_play_state(self, status: protocol.PlayState | None) -> None:
        if status is None:
            return
        if status.selector is not None:
            self._set_selector(status.selector)
        if status.volume is not None:
            self._set_volume(status.volume)
        if status.play_mode is not None:
            self.set("play_mode", status.play_mode_name)
        if status.play_status is not None:
            self.set("play_state", status.media_player_state)
        if status.file_name:
            self.set("media_title", status.file_name.strip())
        if status.jukebox is not None:
            self.set("jukebox_mode", status.jukebox == 1)

    def _set_selector(self, selector: int) -> None:
        self.set("selector", selector)
        name = protocol.SELECTOR_NAMES.get(selector)
        if name:
            self.set("input", name)

    def _set_volume(self, volume: int | None) -> None:
        """Take a volume the unit reported (poll, push or reply).

        While a walk is running the reports lag behind the keystrokes, so they
        are dropped: the walk owns the value and reads the unit itself when it
        is done.
        """
        if volume is None or self._volume_busy:
            return
        volume = max(0, min(50, volume))
        self._volume_actual = volume
        self.set("volume", volume)

    # ------------------------------------------------------------------ #
    # actions used by the entities
    # ------------------------------------------------------------------ #
    @property
    def absolute_volume(self) -> bool:
        if self.volume_method == "absolute":
            return True
        if self.volume_method == "step":
            return False
        return self.model_id in NEW_BT_MODULE_MODELS if self.model_id else False

    async def set_volume(self, target: int) -> None:
        """Move the volume to ``target`` and return once the unit confirmed it.

        Every call only records the wanted value.  One worker owns the link
        and walks towards the latest target, so a slider drag that fires a
        dozen calls produces one smooth walk instead of a dozen overlapping
        ones that each start from a stale value.
        """
        target = max(0, min(50, int(target)))
        self._volume_target = target
        task = self._volume_task
        if task is None or task.done():
            known = self._volume_actual
            if known is None:
                known = self.get("volume")
            if known is not None and int(known) == target:
                return
            self._volume_busy = True
            # Show the wish at once and keep it there, so the slider does not
            # chase the unit's intermediate values.
            self.set("volume", target)
            task = self.hass.async_create_task(self._volume_worker())
            self._volume_task = task
        else:
            self.set("volume", target)
        # Shielded: a caller that goes away must not cancel the walk.
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                return
            raise

    async def step_volume(self, delta: int) -> None:
        """Volume up/down by ``delta``; repeated presses add up."""
        if self._volume_busy and self._volume_target is not None:
            base = self._volume_target
        else:
            base = int(self.get("volume") or 0)
        await self.set_volume(base + delta)

    async def _volume_worker(self) -> None:
        """Walk to the latest target, then check what the unit really has."""
        try:
            retries = 0
            while True:
                if self._volume_actual is None:
                    # First walk, or the link was re-opened in between.
                    self._volume_actual = await self._read_volume()
                    if self._volume_actual is None:
                        return
                if not await self._walk_volume():
                    return
                await asyncio.sleep(VOLUME_SETTLE)
                wanted = self._volume_target
                if wanted != self._volume_actual:
                    continue            # a newer wish arrived while settling
                actual = await self._read_volume()
                if actual is None:
                    return              # unreadable: keep what we believe
                self._volume_actual = actual
                if actual == self._volume_target:
                    return
                if self._volume_target != wanted:
                    continue            # moved again while we were reading
                retries += 1
                if retries > VOLUME_RETRIES:
                    _LOGGER.warning(
                        "volume stays at %s, wanted %s", actual,
                        self._volume_target)
                    return
                _LOGGER.debug("volume is %s, wanted %s, walking again",
                              actual, self._volume_target)
        finally:
            self._volume_busy = False
            self._volume_task = None
            # End on the truth: equal to the wish when it worked, the unit's
            # own value when it did not.
            if self._volume_actual is not None:
                self.set("volume", self._volume_actual)

    async def _walk_volume(self) -> bool:
        """Send +/-1 steps until the unit should be at the target.

        The target is re-read on every step so a new wish redirects the walk.
        Returns False when the link refused a frame.
        """
        for _ in range(VOLUME_MAX_STEPS):
            target = self._volume_target
            current = self._volume_actual
            if target is None or current is None or current == target:
                return True
            up = target > current
            value = current + (1 if up else -1)
            if self.absolute_volume:
                frame = protocol.set_custom_volume(value, not up)
            else:
                frame = protocol.remocon_frame(
                    *(protocol.RC_VOLUME_UP if up else protocol.RC_VOLUME_DOWN))
            if not await self.send(frame):
                return False
            self._volume_actual = value
            await asyncio.sleep(VOLUME_STEP_GAP)
        return True

    async def _read_volume(self) -> int | None:
        """Ask for the sound set and return its volume, or None on timeout."""
        future = asyncio.get_running_loop().create_future()
        self._volume_read = future
        try:
            if not await self.send(protocol.get_soundset()):
                return None
            return await asyncio.wait_for(future, VOLUME_READ_TIMEOUT)
        except asyncio.TimeoutError:
            return None
        finally:
            self._volume_read = None

    async def set_input(self, name: str) -> None:
        selector = next((value for value, label in protocol.SELECTOR_NAMES.items()
                         if label == name), None)
        if selector is None:
            _LOGGER.warning("unknown input %r", name)
            return
        # cmd 18 is the unit's dedicated "set selector" command; the layout
        # based cmd 7 keystroke is only used if the unit rejects it.
        self._pending_input = (name, selector)
        if not await self.send(protocol.set_selector_change(selector)):
            self._pending_input = None

    @property
    def remocon_type(self) -> int:
        """Which remote layout this model uses, 0..17."""
        if self.model_id is None:
            return 0
        return remocon_type(self.model_id, self.region)

    def _on_selector_change(self, frame: bytes) -> None:
        result = protocol.u8(protocol.frame_payload(frame), 0)
        pending, self._pending_input = self._pending_input, None
        if result == protocol.SELECTOR_OK:
            _LOGGER.debug("input change accepted")
            self._refresh_later("selector",
                                protocol.get_general_status(),
                                protocol.get_main_unit_setting(
                                    protocol.GET_SETTING_BASIC),
                                delay=1.0)
            return
        name = pending[0] if pending else "?"
        selector = pending[1] if pending else -1
        reason = protocol.SELECTOR_RESULT_NAMES.get(result, result)

        # INVALID_SELECTOR means the unit has no such input.  The application's
        # own remote switches sources with a cmd 7 keystroke instead, so try
        # the one this model's layout actually has before giving up.  The
        # pending entry is already consumed, so this cannot loop.
        code = protocol.source_code(name, self.remocon_type)
        if result == protocol.SELECTOR_INVALID and code:
            _LOGGER.info(
                "unit refused input %s (selector %s, %s); model %s layout %s, "
                "retrying with remote keystroke %s",
                name, selector, reason, self.model_id, self.remocon_type,
                bytes(code).hex())
            self.hass.async_create_task(self.send(protocol.remocon_frame(*code)))
            return

        _LOGGER.warning(
            "input change to %s refused: %s (selector %s, current %s, "
            "model %s layout %s)",
            name, reason, selector, self.get("input"), self.model_id,
            self.remocon_type)

    async def set_play_mode(self, name: str) -> None:
        pair = PLAY_MODE_PAIRS.get(name)
        if pair is None:
            _LOGGER.warning("unknown play mode %r", name)
            return
        if await self.send(protocol.set_play_mode(pair[0], bool(pair[1]))):
            self.set("play_mode", name)

    async def set_eq_band(self, band: str, level: int) -> None:
        # level arrives in the unit's scale (0..8, 4 = 0 dB) but the entity
        # works in dB, so convert back before remembering it.
        index = {"bass": 0, "mid": 1, "treble": 2}[band]
        if await self.send(protocol.eq_band_set(index, max(0, min(8, level)))):
            self.set(band, max(-4, min(4, level - 4)))
            self.refresh_soundset()

    async def set_eq_preset(self, name: str) -> None:
        preset = next((index for index, label in protocol.EQ_PRESET_NAMES.items()
                       if label == name), None)
        if preset is None:
            _LOGGER.warning("unknown EQ preset %r", name)
            return
        if await self.send(protocol.eq_preset_set(preset)):
            self.set("eq_preset", name)
            # A preset moves bass, mid and treble too.
            self.refresh_soundset()

    def refresh_soundset(self) -> None:
        """Read the sound set again shortly (bursts of changes cost one read)."""
        self._refresh_later("soundset", protocol.get_soundset())

    async def set_surround(self, enabled: bool) -> None:
        if await self.send(protocol.surround_set(enabled)):
            self.set("surround", enabled)
            self.refresh_soundset()

    async def set_dbass(self, level: int) -> None:
        if await self.send(protocol.dbass_set(level)):
            self.set("dbass", level)
            self.refresh_soundset()

    async def set_dbass_beat(self, enabled: bool) -> None:
        if await self.send(protocol.dbass_beat_set(enabled)):
            self.set("dbass_beat", enabled)
            self.refresh_soundset()

    async def set_dj_effect(self, name: str) -> None:
        effect = {
            "off": None,
            "phaser": protocol.DJ_EFFECT_PHASER,
            "filter": protocol.DJ_EFFECT_FILTER,
            "sound chopper": protocol.DJ_EFFECT_SOUND_CHOPPER,
            "electro echo": protocol.DJ_EFFECT_ELECTRO_ECHO,
            "pitch shifter": protocol.DJ_EFFECT_PITCH_SHIFTER,
            "harmonizer": protocol.DJ_EFFECT_HARMONIZER,
        }.get(name)
        if name != "off" and effect is None:
            _LOGGER.warning("unknown DJ effect %r", name)
            return
        frame = protocol.dj_off() if effect is None else protocol.dj_select(effect)
        # No optimistic state: the reply to the GET carries the value from
        # *before* the keystroke and would overwrite anything we guessed.
        await self.send_after_get(protocol.CMD_GET_DJ_EFFECT, frame)

    async def set_dj_level(self, target: int) -> None:
        effect_name = self.get("dj_effect", "off")
        if effect_name == "off":
            _LOGGER.info("no DJ effect active, level change ignored")
            return
        effect = {
            "phaser": protocol.DJ_EFFECT_PHASER,
            "filter": protocol.DJ_EFFECT_FILTER,
            "sound chopper": protocol.DJ_EFFECT_SOUND_CHOPPER,
            "electro echo": protocol.DJ_EFFECT_ELECTRO_ECHO,
            "pitch shifter": protocol.DJ_EFFECT_PITCH_SHIFTER,
            "harmonizer": protocol.DJ_EFFECT_HARMONIZER,
        }[effect_name]
        high = (protocol.DJ_SEMITONE_MAX
                if effect in (protocol.DJ_EFFECT_PITCH_SHIFTER,
                              protocol.DJ_EFFECT_HARMONIZER)
                else protocol.DJ_LEVEL_MAX)
        target = max(0, min(high, int(target)))
        current = int(self.get("dj_level") or 0)
        frames: list[bytes] = []
        guard = 0
        while current != target and guard < 40:
            up = target > current
            frames.append(protocol.dj_level_step(up))
            current += 1 if up else -1
            guard += 1
        if frames:
            # See set_dj_effect: the reply arrives before the keystroke lands.
            await self.send_after_get(protocol.CMD_GET_DJ_EFFECT, *frames)

    async def set_karaoke(self, key: str, value: Any) -> None:
        frame: bytes | None = None
        if key == "karaoke_echo":
            frame = protocol.karaoke_echo(max(0, min(4, int(value))))
        elif key == "karaoke_key":
            frame = protocol.key_control(max(0, min(12, int(value) + 6)))
        elif key == "karaoke_tempo":
            frame = protocol.karaoke_tempo(max(0, min(4, int(value) + 2)))
        elif key == "karaoke_vocal_cancel":
            options = ["off", "cancel 1", "cancel 2", "cancel 3",
                       "cancel L", "cancel R", "cancel L+R"]
            if value in options:
                frame = protocol.karaoke_vocal_cancel(options.index(value))
        elif key == "karaoke_bgm":
            options = ["off", "BGM 1", "BGM 2", "BGM 3"]
            if value in options:
                frame = protocol.karaoke_bgm(options.index(value))
        elif key == "karaoke_mic_eq":
            options = ["singing", "speech"]
            if value in options:
                frame = protocol.karaoke_mic_eq(options.index(value))
        elif key == "karaoke_all_off":
            frame = protocol.karaoke_master_off()
        if frame is None:
            _LOGGER.warning("unsupported karaoke value %r for %s", value, key)
            return
        # No optimistic state: the reply to the GET carries the value from
        # *before* the keystroke and would overwrite anything we guessed.
        await self.send_after_get(protocol.CMD_GET_KARAOKE_EFFECT, frame)

    async def set_illumination(self, payload: dict[str, Any]) -> None:
        color = payload.get("rgb_color") or [255, 255, 255]
        on = str(payload.get("state", "ON")).upper() == "ON"
        red, green, blue = (int(color[0]) & 0xFF, int(color[1]) & 0xFF,
                            int(color[2]) & 0xFF)
        brightness = max(1, min(255, int(payload.get("brightness", 255))))
        if on:
            # The unit has no brightness field, so dim by scaling the colour.
            scale = brightness / 255
            sent = await self.send(protocol.illum_rgb(
                round(red * scale), round(green * scale), round(blue * scale),
                bool(self.get("music_sync"))))
        else:
            sent = await self.send(protocol.illum_on_off(False))
        if not sent:
            return
        self.set("illumination", {
            "state": "ON" if on else "OFF",
            "color_mode": "rgb",
            "brightness": brightness,
            "rgb_color": [red, green, blue],
        })
        self.set("illumination_on", on)

    async def set_illum_option(self, key: str, value: Any) -> None:
        if key == "illumination_on":
            wanted = bool(value)
            if await self.send(protocol.illum_on_off(wanted)):
                self.set("illumination_on", wanted)
        elif key == "music_sync":
            wanted = bool(value)
            if await self.send(protocol.illum_music_sync(wanted)):
                self.set("music_sync", wanted)
        elif key == "illum_color":
            options = ["off", "auto", "color 1", "color 2", "color 3"]
            if value in options:
                if await self.send(protocol.illum_preset(options.index(value))):
                    self.set("illum_color", value)
        elif key == "illum_pattern":
            pattern = max(1, min(10, int(value)))
            if await self.send(protocol.illum_pattern_number(pattern)):
                self.set("illum_pattern", pattern)
