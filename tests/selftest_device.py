"""Self-check for the MAX Juke device layer.

The integration package imports Home Assistant at ``__init__`` time, which is
not available here, so this script registers ``custom_components/maxjuke`` as a
plain package and pulls in only the modules under test.

Run with:  python tests/selftest_device.py
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "maxjuke"

# Register ``maxjuke`` as a package whose __init__ we never execute.
if "maxjuke" not in sys.modules:
    package = types.ModuleType("maxjuke")
    package.__path__ = [str(COMPONENT)]
    sys.modules["maxjuke"] = package

device_module = importlib.import_module("maxjuke.device")
MaxJukeDevice = device_module.MaxJukeDevice
protocol = device_module.protocol

failures: list[str] = []


def check(label: str, actual, expected) -> None:
    if actual != expected:
        failures.append(f"{label}: expected {expected!r}, got {actual!r}")


class FakeTransport:
    """Records everything the device writes."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    def recv(self, size: int, timeout: float = 1.0) -> bytes:
        time.sleep(timeout)
        return b""

    def close(self) -> None:
        pass


class FakeHass:
    """Just enough of Home Assistant for the device layer."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.tasks: list[asyncio.Task] = []

    def async_add_executor_job(self, func, *args):
        return self.loop.run_in_executor(None, func, *args)

    def async_create_task(self, coro):
        task = self.loop.create_task(coro)
        self.tasks.append(task)
        return task


def assert_valid_frames(frames: list[bytes], label: str) -> None:
    for frame in frames:
        if frame[0] != 0xAA:
            failures.append(f"{label}: bad start marker {frame.hex()}")
            continue
        length = (frame[2] << 8) | frame[3]
        if len(frame) != length + 5:
            failures.append(f"{label}: bad length {frame.hex()}")
            continue
        if frame[-1] != protocol.checksum(frame[:-1]):
            failures.append(f"{label}: bad checksum {frame.hex()}")


async def run() -> None:
    hass = FakeHass(asyncio.get_running_loop())
    device = MaxJukeDevice(hass, "AA:BB:CC:DD:EE:FF")
    transport = FakeTransport()
    device._transport = transport
    device.connected = True

    # The registration gate must track the start-up sequence exactly: adding a
    # GET without extending STARTUP_RESPONSES would silently disable every push.
    produced: set[int] = set()
    for request in device.startup_sequence():
        response = protocol.REQUEST_RESPONSE.get(protocol.frame_command(request))
        if response is None:
            failures.append(
                "startup request "
                f"{protocol.frame_command(request)} has no response mapping")
        else:
            produced.add(response)
    check("STARTUP_RESPONSES matches startup_sequence",
          produced, set(device_module.STARTUP_RESPONSES))

    # A poll must ask again for anything the start-up burst never got, or one
    # lost reply disables cmd 159/170 pushes until the link is dropped.
    device._startup_replies.clear()
    retried = {protocol.frame_command(frame)
               for frame in device.poll_sequence()}
    missing = set(device_module.STARTUP_RESPONSES)
    missing.discard(protocol.RES_GENERAL_STATUS)
    missing.discard(protocol.RES_SOUNDSET)
    missing.discard(protocol.RES_BATTERY_STATUS)
    missing.discard(protocol.RES_GET_MAIN_UNIT_SETTING)
    for response in missing:
        request = protocol.RESPONSE_TO_REQUEST[response]
        if request not in retried:
            failures.append(f"poll does not retry the missing request {request}")

    async def settle(seconds: float = 0.8) -> None:
        """Bursts sleep FRAME_GAP between frames; give the executor its time."""
        await asyncio.sleep(seconds)
        pending = [task for task in hass.tasks if not task.done()]
        if pending:
            await asyncio.wait(pending, timeout=5)

    # ---------------------------------------------------- start-up sequence
    startup = device.startup_sequence()
    check("startup frame count", len(startup), 9)
    assert_valid_frames(startup, "startup")

    # --------------------------------------------------------- device status
    device._handle_frames([protocol.build_frame(
        protocol.RES_DEVICE_STATUS, bytes([1, 32, 13, 5, 1, 0, 0, 10, 0, 0, 1]))])
    check("model name", device.model_name, "SC-UA7")
    check("selector from device status", device.get("input"), "Bluetooth")

    # The rest of the start-up burst.  Notification registration waits for the
    # whole set, otherwise cmd 25 would snapshot volume and selector as zero.
    for frame in (
        protocol.build_frame(protocol.RES_JBBT_DEVICE_TYPE, bytes([0])),
        protocol.build_frame(
            protocol.RES_GENERAL_STATUS,
            bytes([3, 25, 5, 0, 1, 0, 0, 1]) + b"Song.mp3".ljust(32, b"\x00")),
        protocol.build_frame(protocol.RES_GET_MAIN_UNIT_SETTING,
                             bytes([2, 5, 30, 1, 0, 1, 1, 3, 7])),
        protocol.build_frame(protocol.RES_SOUNDSET,
                             bytes([5, 4, 3, 32, 25, 1, 6, 1])),
        protocol.build_frame(protocol.RES_DJ_EFFECT,
                             bytes([1, 4, 0, 0, 0, 12, 12, 1])),
        protocol.build_frame(protocol.RES_KARAOKE_EFFECT,
                             bytes([1, 2, 3, 7, 1, 2, 1, 0x3F])),
        protocol.build_frame(protocol.RES_BATTERY_STATUS, bytes([1, 1, 0, 80])),
    ):
        device._handle_frames([frame])
    await settle()

    # cmd 25 + 32 + 43 x2 + 41 must follow the complete start-up burst
    check("notification frames sent", len(transport.sent), 5)
    assert_valid_frames(transport.sent, "notifications")
    check("event status payload",
          protocol.frame_payload(transport.sent[0]), bytes([0, 25, 5, 0, 0]))
    transport.sent.clear()

    # ------------------------------------------------------ general status
    device._handle_frames([protocol.build_frame(
        protocol.RES_GENERAL_STATUS,
        bytes([3, 25, 5, 0, 1, 0, 0, 1]) + b"Song.mp3".ljust(32, b"\x00"))])
    check("play state", device.get("play_state"), "PLAYING")
    check("play mode", device.get("play_mode"), "Random")
    check("volume", device.get("volume"), 25)
    check("media title", device.get("media_title"), "Song.mp3")

    # -------------------------------------------------- main unit settings
    device._handle_frames([protocol.build_frame(
        protocol.RES_GET_MAIN_UNIT_SETTING,
        bytes([2, 5, 30, 1, 0, 1, 1, 3, 7]))])
    check("mute", device.get("mute"), True)
    check("firmware", device.firmware, "3.07")
    check("input from settings", device.get("input"), "Bluetooth")

    # ----------------------------------------------------------- sound set
    device._handle_frames([protocol.build_frame(
        protocol.RES_SOUNDSET, bytes([5, 4, 3, 32, 25, 1, 6, 1]))])
    check("bass dB", device.get("bass"), 1)
    check("treble dB", device.get("treble"), -1)
    check("EQ preset", device.get("eq_preset"), "Standard")
    check("dbass", device.get("dbass"), 6)
    check("surround", device.get("surround"), True)

    # -------------------------------------------------------- DJ / karaoke
    device._handle_frames([protocol.build_frame(
        protocol.RES_DJ_EFFECT, bytes([1, 4, 0, 0, 0, 12, 12, 1]))])
    check("dj effect", device.get("dj_effect"), "phaser")
    check("dj level", device.get("dj_level"), 4)

    device._handle_frames([protocol.build_frame(
        protocol.RES_KARAOKE_EFFECT, bytes([1, 2, 3, 7, 1, 2, 1, 0x3F]))])
    check("karaoke echo", device.get("karaoke_echo"), 3)
    check("karaoke key", device.get("karaoke_key"), 1)
    check("karaoke tempo", device.get("karaoke_tempo"), -1)
    check("vocal cancel", device.get("karaoke_vocal_cancel"), "cancel 2")
    check("bgm", device.get("karaoke_bgm"), "BGM 2")
    check("mic eq", device.get("karaoke_mic_eq"), "speech")

    # ------------------------------------------------------------ battery
    device._handle_frames([protocol.build_frame(
        protocol.RES_BATTERY_STATUS, bytes([1, 1, 0, 80]))])
    check("battery", device.get("battery"), 80)
    check("charging", device.get("charging"), True)
    check("on ac", device.get("on_ac"), True)

    # --------------------------------------------------- pushed notification
    device._handle_frames([protocol.build_frame(
        protocol.NOTIFY_LATEST_CONDITION,
        bytes([0, 30, 5, 1, 1, 0, 0, 1]) + b"New.mp3".ljust(32, b"\x00"))])
    check("pushed volume", device.get("volume"), 30)
    check("pushed title", device.get("media_title"), "New.mp3")

    device._handle_frames([protocol.build_frame(
        protocol.NOTIFY_MAIN_UNIT_SETTING, bytes([1, 1, 0, 4]))])
    check("illumination on", device.get("illumination_on"), True)
    check("illumination pattern", device.get("illum_pattern"), 4)

    # -------------------------------------------------------- command paths
    await settle()
    transport.sent.clear()

    soundset_get = protocol.get_soundset()

    async def answer_reads(volume_of) -> None:
        """Play the unit: answer every cmd 20 with the volume it would hold."""
        answered = 0
        for _ in range(400):
            await asyncio.sleep(0.01)
            reads = [f for f in transport.sent if f == soundset_get]
            while answered < len(reads):
                answered += 1
                device._handle_frames([protocol.build_frame(
                    protocol.RES_SOUNDSET,
                    bytes([5, 4, 3, 32, volume_of(), 1, 6, 1]))])
            if device._volume_task is None and answered:
                return

    def volume_steps() -> list[bytes]:
        return [f for f in transport.sent if f != soundset_get]

    # --- volume: one +/-1 keystroke per step, verified by a read at the end ---
    seen: list[int | None] = []
    device.add_listener(lambda: seen.append(device.get("volume")))
    await asyncio.gather(device.set_volume(35), answer_reads(lambda: 35))
    check("step volume frames", len(volume_steps()), 5)
    assert_valid_frames(transport.sent, "volume steps")
    check("volume state", device.get("volume"), 35)
    check("volume walk is over", device._volume_busy, False)
    # The slider must go to the wish and stay there, never chase the unit.
    check("volume never bounced", sorted({v for v in seen if v}), [35])

    # --- reports that lag behind the walk must not move the slider ---
    await settle()
    transport.sent.clear()
    seen.clear()

    async def lagging_pushes() -> None:
        for lagging in (31, 32, 33):
            await asyncio.sleep(0.12)
            device._handle_frames([protocol.build_frame(
                protocol.NOTIFY_LATEST_CONDITION,
                bytes([0, lagging, 5, 1, 1, 0, 0, 1])
                + b"x".ljust(32, b"\x00"))])

    await asyncio.gather(device.set_volume(45), lagging_pushes(),
                         answer_reads(lambda: 45))
    check("lagging pushes were ignored", sorted({v for v in seen if v}), [45])
    check("volume after lagging pushes", device.get("volume"), 45)

    # --- a slider drag fires many calls: they share one walk ---
    await settle()
    transport.sent.clear()
    await asyncio.gather(device.set_volume(20), device.set_volume(25),
                         device.set_volume(18), answer_reads(lambda: 18))
    check("drag ends on the last wish", device.get("volume"), 18)
    check("drag walks straight down", len(volume_steps()), 27)

    # --- the unit disagrees after the walk: walk again from its real value ---
    await settle()
    transport.sent.clear()
    reported = iter([22, 20])           # the first read shows two lost steps
    await asyncio.gather(device.set_volume(20),
                         answer_reads(lambda: next(reported)))
    check("volume recovered after a lost step", device.get("volume"), 20)

    # --- cmd 40 models walk with the stepped value, like the application ---
    await settle()
    transport.sent.clear()
    device.volume_method = "absolute"
    await asyncio.gather(device.set_volume(23), answer_reads(lambda: 23))
    check("absolute volume payloads",
          [protocol.frame_payload(f) for f in volume_steps()],
          [bytes([0x01, 21, 0x00]), bytes([0x01, 22, 0x00]),
           bytes([0x01, 23, 0x00])])
    device.volume_method = "step"

    await settle()
    transport.sent.clear()
    await device.set_input("AUX 1")
    check("input frame", transport.sent[-1],
          protocol.build_frame(protocol.CMD_SET_SELECTOR_CHANGE, bytes([8])))

    # Model 32 / region 13 uses remote layout 13, where Bluetooth is
    # (0x00, 0xA5).  A refused cmd 18 must fall back to that keystroke.
    check("layout for model 32 region 13", device.remocon_type, 13)
    check("remote code for Bluetooth",
          protocol.source_code("Bluetooth", device.remocon_type),
          (0x00, 0xA5))

    transport.sent.clear()
    await device.set_input("Bluetooth")
    check("input frame is cmd 18", transport.sent[-1],
          protocol.build_frame(protocol.CMD_SET_SELECTOR_CHANGE, bytes([5])))
    device._handle_frames([protocol.build_frame(
        protocol.RES_SELECTOR_CHANGE, bytes([protocol.SELECTOR_INVALID]))])
    await settle()
    check("refused input falls back to the remote keystroke",
          transport.sent[-1], protocol.remocon_frame(0x00, 0xA5))

    # The fallback is one-shot: the pending entry was consumed, so an
    # unsolicited refusal must not push anything else onto the link.
    transport.sent.clear()
    device._handle_frames([protocol.build_frame(
        protocol.RES_SELECTOR_CHANGE, bytes([protocol.SELECTOR_INVALID]))])
    await settle()
    check("refusal without a pending change sends nothing",
          transport.sent, [])

    await settle()
    transport.sent.clear()
    await device.set_play_mode("Random")
    check("play mode frame", transport.sent[-1],
          protocol.build_frame(protocol.CMD_SET_MAIN_UNIT_SETTING,
                               bytes([4, 3, 0])))

    await settle()
    transport.sent.clear()
    await device.set_eq_band("bass", 4)          # 0 dB
    check("eq frame", transport.sent[-1],
          protocol.build_frame(protocol.CMD_NOTIFY_REMCON_CODE,
                               bytes([0x01, 0x04])))

    # --- read-before-write: the GET goes out now, the keystroke after it ---
    await settle()
    transport.sent.clear()
    await device.set_dj_effect("filter")
    await settle()
    check("dj get sent", transport.sent[0],
          protocol.build_frame(protocol.CMD_GET_DJ_EFFECT))

    transport.sent.clear()
    device._handle_frames([protocol.build_frame(
        protocol.RES_DJ_EFFECT, bytes([1, 4, 0, 0, 0, 12, 12, 1]))])
    await settle()
    check("dj follow-up", transport.sent[0],
          protocol.build_frame(protocol.CMD_NOTIFY_REMCON_CODE,
                               bytes([0x01, 0x86])))
    check("dj re-read after the keystroke", transport.sent[-1],
          protocol.build_frame(protocol.CMD_GET_DJ_EFFECT))

    await settle()
    transport.sent.clear()
    await device.set_karaoke("karaoke_echo", 2)
    await settle()
    check("karaoke get sent", transport.sent[0],
          protocol.build_frame(protocol.CMD_GET_KARAOKE_EFFECT))

    transport.sent.clear()
    device._handle_frames([protocol.build_frame(
        protocol.RES_KARAOKE_EFFECT, bytes([1, 0, 2, 6, 2, 0, 0, 0x3F]))])
    await settle()
    check("karaoke follow-up", transport.sent[0],
          protocol.build_frame(protocol.CMD_NOTIFY_REMCON_CODE,
                               bytes([0x01, 0x5B])))
    check("karaoke re-read after the keystroke", transport.sent[-1],
          protocol.build_frame(protocol.CMD_GET_KARAOKE_EFFECT))
    check("karaoke echo state", device.get("karaoke_echo"), 2)

    await settle()
    transport.sent.clear()
    await device.set_illumination({"state": "ON", "rgb_color": [10, 20, 30]})
    check("illumination payload",
          protocol.frame_payload(transport.sent[-1]),
          bytes([2, 10, 20, 30]) + bytes([0xFF] * 9) + bytes([0]))

    # -------------------------------------------------------- poll sequence
    assert_valid_frames(device.poll_sequence(), "poll")

    # ------------------------------------------------------------ teardown
    await settle()
    device.stop()


def main() -> int:
    asyncio.run(run())
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for failure in failures:
            print("  -", failure)
        return 1
    print("all device checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
