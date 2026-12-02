"""Self-check for the MAX Juke protocol module.

The integration package imports Home Assistant at ``__init__`` time, which is
not available here, so this script registers ``custom_components/maxjuke`` as a
plain package and pulls in only the module under test.

Run with:  python tests/selftest_protocol.py
"""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "maxjuke"

if "maxjuke" not in sys.modules:
    package = types.ModuleType("maxjuke")
    package.__path__ = [str(COMPONENT)]
    sys.modules["maxjuke"] = package

protocol = importlib.import_module("maxjuke.protocol")

failures: list[str] = []


def check(label: str, actual, expected) -> None:
    if actual != expected:
        failures.append(f"{label}: expected {expected!r}, got {actual!r}")


def hexs(data: bytes) -> str:
    return " ".join(f"{byte:02X}" for byte in data)


# --- framing ---------------------------------------------------------------
# Java's calcCheckSum sums bytes[0 .. length+4) while bytes[length+4] is still
# the zero the array was created with, i.e. header + payload only.
check("empty cmd 39", hexs(protocol.get_dj_effect()), "AA 27 00 00 2F")
check("empty cmd 36", hexs(protocol.get_karaoke_effect()), "AA 24 00 00 32")
check("empty cmd 20", hexs(protocol.get_soundset()), "AA 14 00 00 42")
check("empty cmd 38", hexs(protocol.get_battery_status()), "AA 26 00 00 30")
check("empty cmd 1", hexs(protocol.get_device_status()), "AA 01 00 00 55")
check("cmd 18 input", hexs(protocol.set_selector_change(8)),
      "AA 12 00 01 08 3B")

# Verified against the application's own tables (DJEffectFragment)
check("dj level up", hexs(protocol.dj_level_step(True)), "AA 07 00 02 01 83 C9")
check("dj off", hexs(protocol.dj_off()), "AA 07 00 02 01 82 CA")
check("dj select filter payload",
      hexs(protocol.dj_select(protocol.DJ_EFFECT_FILTER)[:6]),
      "AA 07 00 02 01 86")

# --- checksum round trip ---------------------------------------------------
for command in range(0, 255, 7):
    frame = protocol.build_frame(command, bytes(range(20)))
    check(f"checksum cmd {command}",
          frame[-1], protocol.checksum(frame[:-1]))

# --- decoder ---------------------------------------------------------------
decoder = protocol.FrameDecoder()
good = protocol.build_frame(protocol.RES_GENERAL_STATUS, bytes(40))
frames = decoder.feed(b"\x01\x02" + good[:3] + good + b"\x99")
check("decoder recovers", len(frames), 1)
check("decoder payload", len(protocol.frame_payload(frames[0])), 40)

decoder = protocol.FrameDecoder()
frame = protocol.build_frame(protocol.RES_SOUNDSET, bytes(range(8)))
check("partial 1", decoder.feed(frame[:3]), [])
check("partial 2", len(decoder.feed(frame[3:])), 1)

# A 0xAA sitting in the last three bytes was never evaluated as a header, so
# it must survive the "nothing to wait for" cleanup or the next frame is lost.
decoder = protocol.FrameDecoder()
tail_marker = bytes([1, 2, 3, 4, 5, 0xAA])
check("noise with trailing marker", decoder.feed(tail_marker), [])
check("trailing marker kept", 0xAA in bytes(decoder._buffer), True)
check("next frame survives", decoder.feed(frame), [frame])

# Out-of-range lookups must fail loudly instead of sending a wrong code.
for label, call in (
    ("eq preset", lambda: protocol.eq_preset_set(33)),
    ("dj effect", lambda: protocol.dj_select(0)),
    ("vocal cancel", lambda: protocol.karaoke_vocal_cancel(7)),
    ("key index", lambda: protocol.key_control(13)),
):
    try:
        call()
    except ValueError:
        pass
    else:
        failures.append(f"{label}: expected ValueError")

# --- sound set -------------------------------------------------------------
sound = protocol.parse_soundset(
    protocol.build_frame(protocol.RES_SOUNDSET, bytes([4, 4, 3, 5, 25, 1, 6, 1])))
check("bass db", sound.bass_db, 0)
check("treble db", sound.treble_db, -1)
check("volume", sound.volume, 25)
check("preset name", sound.preset_name, "Rock")
check("dbass", sound.dbass, 6)

# the application inverts the level when it builds the SET code
check("eq bass 0dB", hexs(protocol.eq_band_set(0, 4)[:6]), "AA 07 00 02 01 04")
check("eq bass +4", hexs(protocol.eq_band_set(0, 8)[:6]), "AA 07 00 02 01 00")
check("eq treble -4", hexs(protocol.eq_band_set(2, 0)[:6]), "AA 07 00 02 01 1A")
check("surround on", hexs(protocol.surround_set(True)[:6]), "AA 07 00 02 01 1B")
check("dbass 1", hexs(protocol.dbass_set(1)[:6]), "AA 07 00 02 01 37")
check("dbass off", hexs(protocol.dbass_set(0)[:6]), "AA 07 00 02 01 36")

# --- dj / karaoke ----------------------------------------------------------
dj = protocol.parse_dj_effect(
    protocol.build_frame(protocol.RES_DJ_EFFECT,
                         bytes([1, 4, 0, 0, 0, 12, 12, 1])))
check("dj supported", dj.supported, True)
check("dj phaser", dj.phaser, 4)
check("dj active", dj.active_name, "phaser")

kc = protocol.parse_karaoke_effect(
    protocol.build_frame(protocol.RES_KARAOKE_EFFECT,
                         bytes([1, 2, 3, 7, 1, 2, 1, 0x3F])))
check("kc vocal", kc.vocal_cancel, 2)
check("kc key", kc.key_semitones, 1)
check("kc tempo", kc.tempo_steps, -1)
check("kc support", kc.supports(0x02), True)

check("karaoke off payload",
      hexs(protocol.karaoke_master_off()[:6]), "AA 07 00 02 01 52")
check("vocal cancel lr payload",
      hexs(protocol.karaoke_vocal_cancel(6)[:6]), "AA 07 00 02 01 7F")
check("echo 4 payload", hexs(protocol.karaoke_echo(4)[:6]), "AA 07 00 02 01 5D")
check("key +6 payload", hexs(protocol.key_control(12)[:6]), "AA 07 00 02 01 6A")
check("tempo -2 payload", hexs(protocol.karaoke_tempo(0)[:6]),
      "AA 07 00 02 01 6B")

# --- battery ---------------------------------------------------------------
battery = protocol.parse_battery(
    protocol.build_frame(protocol.RES_BATTERY_STATUS, bytes([1, 1, 0, 80])))
check("battery ac", battery.on_ac, True)
check("battery pct", battery.percent, 80)

# --- device status ---------------------------------------------------------
dev = protocol.parse_device_status(
    protocol.build_frame(protocol.RES_DEVICE_STATUS,
                         bytes([1, 32, 13, 5, 1, 0, 0, 10, 0, 0, 1])))
check("model", dev.model_id, 32)
check("region", dev.region, 13)
check("selector", dev.selector, 5)
check("total music", dev.total_music, 10)

# --- play state (151 and 159 share one layout) -----------------------------
payload = bytes([3, 20, 5, 0, 1, 0, 0, 1]) + b"Song title.mp3".ljust(32, b"\x00")
general = protocol.build_frame(protocol.RES_GENERAL_STATUS, payload)
state = protocol.parse_general_status(general)
check("selector", state.selector, 5)
check("volume", state.volume, 20)
check("state", state.media_player_state, "PLAYING")
check("mode", state.play_mode_name, "Random")
check("title", state.file_name.strip(), "Song title.mp3")
check("wrong id rejected",
      protocol.parse_general_status(
          protocol.build_frame(protocol.NOTIFY_LATEST_CONDITION, payload)), None)
check("latest accepted",
      protocol.parse_latest_condition(
          protocol.build_frame(protocol.NOTIFY_LATEST_CONDITION, payload)).volume,
      20)

# --- main unit settings ----------------------------------------------------
basic = protocol.build_frame(
    protocol.RES_GET_MAIN_UNIT_SETTING,
    bytes([2, 4, 30, 1, 0, 1, 1, 3, 4]))
parsed = protocol.parse_main_unit_setting(basic)
check("basic kind", isinstance(parsed, protocol.MainUnitSettings), True)
check("basic volume", parsed.volume, 30)
check("basic mute", parsed.mute, True)
check("basic fw", parsed.firmware, "3.04")

illum = protocol.build_frame(
    protocol.NOTIFY_MAIN_UNIT_SETTING, bytes([1, 1, 0, 3]))
parsed = protocol.parse_main_unit_setting(illum)
check("illum kind", isinstance(parsed, protocol.IllumSettings), True)
check("illum on", parsed.on, True)
check("illum pattern", parsed.pattern, 3)

# --- command payloads ------------------------------------------------------
check("event status",
      hexs(protocol.frame_payload(
          protocol.set_event_status(0, 25, 5, 0, 1))), "00 19 05 00 01")
check("battery notify",
      hexs(protocol.frame_payload(protocol.set_battery_notify(True))), "01")
check("absolute volume",
      hexs(protocol.frame_payload(protocol.set_custom_volume(30, False))),
      "01 1E 00")
check("illumination rgb",
      hexs(protocol.frame_payload(
          protocol.illum_rgb(10, 20, 30, False))),
      "02 0A 14 1E " + " ".join(["FF"] * 9) + " 00")
check("illumination pattern",
      hexs(protocol.frame_payload(protocol.illum_pattern_number(5))), "06 05")
check("play mode",
      hexs(protocol.frame_payload(protocol.set_play_mode(3, False))), "04 03 00")
check("play mode with repeat",
      hexs(protocol.frame_payload(protocol.set_play_mode(1, True))), "04 01 01")

# --- describe --------------------------------------------------------------
check("describe", protocol.describe(protocol.get_dj_effect()),
      "CMD_GET_DJ_EFFECT(39) payload=")


# --- request/response pairing ---------------------------------------------
# The read-before-write queue is keyed on the request while replies arrive
# under a different id, so a broken pair silently strands or misfires a
# queued keystroke.
check("pairing is one to one",
      len(protocol.RESPONSE_TO_REQUEST), len(protocol.REQUEST_RESPONSE))
for _request, _response in protocol.REQUEST_RESPONSE.items():
    if protocol.RESPONSE_TO_REQUEST.get(_response) != _request:
        failures.append(f"pairing broken: {_request} -> {_response}")
for _response in protocol.RESPONSE_TO_REQUEST:
    if _response not in set(protocol.REQUEST_RESPONSE.values()):
        failures.append(f"stray response id {_response}")


def main() -> int:
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for failure in failures:
            print("  -", failure)
        return 1
    print("all protocol checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
