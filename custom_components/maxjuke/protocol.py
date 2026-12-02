"""MAX Juke Bluetooth SPP protocol: framing, command builders, response parsers.

Reconstructed from the decompiled Panasonic MAX Juke app 1.9.11 (build 19112).

Wire format
-----------
    0xAA | cmd (u8) | length (u16 big endian) | payload (length bytes) | checksum

``checksum = (-(sum of every byte before it)) & 0xFF``, i.e. the two's
complement of the running total, which is what the app's ``calcCheckSum``
computes:

    int total = 0;
    for (int i = 0; i < length + 4; i++) total += bytes[i];
    return (byte) (((total ^ -1) + 1) & 0xFF);

Every frame handed to the listeners is complete, so throughout this module
``frame[4]`` is payload byte 0 and ``frame[4 + length]`` is the checksum.
Payload byte 0 of a response is the generic result byte (``RetData.mResult``).
For many responses that same byte doubles as the first data field - the parsers
in this module read it as whatever the Java class assigns it, so never skip it
just because it looks like a status.

Offsets below are *frame* offsets unless the name says payload.
"""

from __future__ import annotations

from dataclasses import dataclass

START_OF_PACKET = 0xAA

# --------------------------------------------------------------------------- #
# Command ids
# --------------------------------------------------------------------------- #
CMD_GET_DEVICE_STATUS = 1
CMD_NOTIFY_REMCON_CODE = 7
CMD_SET_ILLUM_PARAM = 9
CMD_GET_JBBT_DEVICE_TYPE = 13
CMD_SET_SELECTOR_CHANGE = 18
CMD_GET_SOUNDSET = 20
CMD_GET_GENERAL_STATUS = 23
CMD_SET_EVENT_STATUS = 25
CMD_NOTIFY_LATEST_CONDITION_START = 32
CMD_GET_KARAOKE_EFFECT = 36
CMD_GET_BATTERY_STATUS = 38
CMD_GET_DJ_EFFECT = 39
CMD_SET_CUSTOM_COMMAND = 40
CMD_SET_NOTIFY_BATTERY_STAT_ON_OFF = 41
CMD_SET_NOTIFY_COMMAND_ON_OFF = 43
CMD_SET_MAIN_UNIT_SETTING = 44
CMD_GET_MAIN_UNIT_SETTING = 45

# Responses / notifications
RES_DEVICE_STATUS = 129
RES_ILLUM_PARAM = 137
RES_JBBT_DEVICE_TYPE = 141
RES_SELECTOR_CHANGE = 146
RES_ERROR_MSG = 147
RES_SOUNDSET = 148
RES_MEMORY_SIZE = 149
RES_FTP_START_ERROR_MSG = 150
RES_GENERAL_STATUS = 151
RES_EVENT_STATUS = 153
NOTIFY_LATEST_CONDITION = 159
RES_KARAOKE_EFFECT = 164
RES_BATTERY_STATUS = 166
RES_DJ_EFFECT = 167
RES_CUSTOM_COMMAND = 168
RES_NOTIFY_BATTERY_STAT_ON_OFF = 169
NOTIFY_BATTERY_STATUS = 170
RES_NOTIFY_COMMAND_ON_OFF = 171
RES_SET_MAIN_UNIT_SETTING = 172
RES_GET_MAIN_UNIT_SETTING = 173
NOTIFY_MAIN_UNIT_SETTING = 174

# --------------------------------------------------------------------------- #
# Framing
# --------------------------------------------------------------------------- #
def checksum(data: bytes) -> int:
    """Two's complement of the sum of ``data`` (the app's ``calcCheckSum``)."""
    return (-(sum(data) & 0xFF)) & 0xFF

def build_frame(command: int, payload: bytes = b"") -> bytes:
    length = len(payload)
    head = bytes([START_OF_PACKET, command & 0xFF, (length >> 8) & 0xFF, length & 0xFF])
    body = head + payload
    return body + bytes([checksum(body)])

def remocon_frame(group: int, code: int) -> bytes:
    """Build a cmd 7 (NotifyRemconCode) frame carrying one keystroke.

    Payload is always two bytes: the "machine bit" (group) then the command
    code.  ``RemoconFragment`` logs them as
    ``send Machine bit = 0x.., Command code = 0x..``.
    """
    return build_frame(CMD_NOTIFY_REMCON_CODE, bytes([group & 0xFF, code & 0xFF]))

class FrameDecoder:
    """Incremental parser: feed raw socket bytes, get complete frames back."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buffer.extend(data)
        frames: list[bytes] = []
        while True:
            found = self._extract()
            if found is None:
                break
            frames.append(found)
        return frames

    def _extract(self) -> bytes | None:
        """Return the next checksum-valid frame, or ``None`` if the buffer does
        not hold one yet.

        Scanning every ``0xAA`` marker instead of trusting the first one keeps a
        stray marker inside an earlier frame's payload from stalling the stream:
        a candidate is only accepted once its checksum matches, and when nothing
        validates we keep the buffer from the earliest plausible candidate so a
        frame split across two reads is never thrown away.
        """
        buf = self._buffer
        if len(buf) < 4:
            # Not even a header yet: drop leading noise but never a marker.
            marker = buf.find(START_OF_PACKET) if buf else -1
            if marker < 0:
                buf.clear()
            elif marker:
                del buf[:marker]
            return None

        wait_at: int | None = None
        index = 0
        limit = len(buf) - 4
        while index <= limit:
            if buf[index] != START_OF_PACKET:
                index += 1
                continue
            length = (buf[index + 2] << 8) | buf[index + 3]
            total = length + 5
            if total > 4096:         # no real frame is this big: marker was noise
                index += 1
                continue
            if len(buf) < total:
                if wait_at is None:
                    wait_at = index
                index += 1
                continue
            candidate = bytes(buf[index:index + total])
            if candidate[-1] == checksum(candidate[:-1]):
                del buf[:index + total]
                return candidate
            index += 1

        if wait_at is not None:
            if wait_at:
                del buf[:wait_at]
        else:
            # Nothing to wait for.  Drop the noise but keep a marker sitting in
            # the last three bytes: the loop above never evaluated it, and the
            # rest of its frame is still on its way.
            tail = buf.rfind(START_OF_PACKET)
            if tail > len(buf) - 4:
                del buf[:tail]
            else:
                buf.clear()
        return None

def frame_payload(frame: bytes) -> bytes:
    """Return the payload of a complete, checksum-verified frame."""
    length = (frame[2] << 8) | frame[3]
    return frame[4:4 + length]

def frame_command(frame: bytes) -> int:
    return frame[1]

def u8(data: bytes, index: int, default: int = 0) -> int:
    return data[index] if index < len(data) else default

def u16(data: bytes, index: int, default: int = 0) -> int:
    if index + 1 >= len(data):
        return default
    return (data[index] << 8) | data[index + 1]

def ascii_string(data: bytes, start: int, length: int) -> str:
    raw = data[start:start + length]
    return raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()

# --------------------------------------------------------------------------- #
# cmd 25 SetEventStatus / cmd 32..33 latest-condition notifications
# --------------------------------------------------------------------------- #
def set_event_status(play_mode: int, volume: int, selector: int,
                     play_status: int, repeat: int) -> bytes:
    """Register the last known state so the unit pushes cmd 159 on changes.

    ``SelectorPlayingFragment.requestSetEventStatus``:
        sendByteSpp(25, {playMode, volume, selector, playStatus, repeat})
    """
    return build_frame(CMD_SET_EVENT_STATUS, bytes([
        play_mode & 0xFF, volume & 0xFF, selector & 0xFF,
        play_status & 0xFF, repeat & 0xFF,
    ]))

def notify_latest_condition_start() -> bytes:
    return build_frame(CMD_NOTIFY_LATEST_CONDITION_START)

def get_device_status() -> bytes:
    return build_frame(CMD_GET_DEVICE_STATUS)

def get_jbbt_device_type() -> bytes:
    return build_frame(CMD_GET_JBBT_DEVICE_TYPE)

# RetJBBTDeviceTypeData: payload byte 0 tells whether the unit is standalone
# or acting as a jukebox slave.  MainActivity maps this to mode 1 / mode 2.
JBBT_HOST = 0
JBBT_GUEST = 1
JBBT_NOT_JUKEBOX = 2

JBBT_NAMES = {
    JBBT_HOST: "standalone",
    JBBT_GUEST: "jukebox guest",
    JBBT_NOT_JUKEBOX: "standalone",
}

def parse_jbbt_device_type(frame: bytes) -> int | None:
    payload = frame_payload(frame)
    if not payload:
        return None
    return u8(payload, 0)

# Response 146 RetSelectorChange result codes
SELECTOR_OK = 0
SELECTOR_NO_DEVICE = 1
SELECTOR_RECORDING = 2
SELECTOR_INVALID = 3
SELECTOR_BAD_PARAM = 4

SELECTOR_RESULT_NAMES = {
    SELECTOR_OK: "ok",
    SELECTOR_NO_DEVICE: "no device",
    SELECTOR_RECORDING: "recording in progress",
    SELECTOR_INVALID: "invalid input",
    SELECTOR_BAD_PARAM: "bad parameter",
}

# Response 168 RetSetCustomCommand result codes.  Java names 1
# RESULT_REC_IN_PROGRESS: the unit is busy and refused the value.
CUSTOM_BUSY = 1

def get_general_status() -> bytes:
    return build_frame(CMD_GET_GENERAL_STATUS)

# --------------------------------------------------------------------------- #
# cmd 9 SetIllumParam
# --------------------------------------------------------------------------- #
ILLUM_SUB_RGB = 2
ILLUM_SUB_MUSIC_SYNC = 4
ILLUM_SUB_PRESET = 6
ILLUM_SUB_ON_OFF = 7

# cmd 7 illumination dimmer.  The T-MAX pair below; Type6 models use
# (0x01, 0x8B) up and (0x01, 0x8C) down instead.
RC_ILLUM_UP_TMAX = (0x00, 0x0B)         # 00 0B
RC_ILLUM_DOWN_TMAX = (0x00, 0x0C)       # 00 0C

def illum_rgb(red: int, green: int, blue: int, music_sync: bool = False) -> bytes:
    """cmd 9 sub 2: direct RGB colour for the speaker area (14 bytes)."""
    payload = bytearray(14)
    payload[0] = ILLUM_SUB_RGB
    payload[1] = red & 0xFF
    payload[2] = green & 0xFF
    payload[3] = blue & 0xFF
    for i in range(4, 13):
        payload[i] = 0xFF
    payload[13] = 1 if music_sync else 0
    return build_frame(CMD_SET_ILLUM_PARAM, bytes(payload))

def illum_music_sync(enabled: bool) -> bytes:
    """cmd 9 sub 4: toggle music sync without touching the colour."""
    return build_frame(CMD_SET_ILLUM_PARAM, bytes([
        ILLUM_SUB_MUSIC_SYNC, 1 if enabled else 0,
    ]))

# cmd 9 sub 6: the AKX 4-colour models take a preset slot (0 off, 1 auto,
# 2..4 colour), while Type6 models take a pattern number instead (1..10).
def illum_preset(preset: int, music_sync: bool = False) -> bytes:
    """cmd 9 sub 6 (AKX 4-colour): off/auto/slot1..slot3."""
    return build_frame(CMD_SET_ILLUM_PARAM, bytes([
        ILLUM_SUB_PRESET, preset & 0xFF, 1 if music_sync else 0,
    ]))

def illum_pattern_number(pattern: int) -> bytes:
    """cmd 9 sub 6 (Type6): pattern number 1..10, no music-sync byte."""
    return build_frame(CMD_SET_ILLUM_PARAM, bytes([
        ILLUM_SUB_PRESET, pattern & 0xFF,
    ]))

def illum_on_off(on: bool) -> bytes:
    """cmd 9 sub 7: illumination master switch (Type6)."""
    return build_frame(CMD_SET_ILLUM_PARAM, bytes([
        ILLUM_SUB_ON_OFF, 1 if on else 0,
    ]))

# The 191 byte sub-1 pattern-table write needs the model specific TIME/PWM
# tables from the app, so it is not exposed here.  Sub 2..7 cover the
# Type6/T-MAX/Max2020 families; the AKX families pick their colour and switch
# illumination off with cmd 7 keystrokes instead (blue 118, red 119, green 120,
# magenta 121, yellow 122, cyan 123, auto 125, off 126, music sync 128/129),
# which this integration does not send yet.

# --------------------------------------------------------------------------- #
# cmd 43 / 44 / 45 main unit settings
# --------------------------------------------------------------------------- #
NOTIFY_CATEGORY_ILLUM = 2
NOTIFY_CATEGORY_DEVICE = 3

MAIN_SETTING_PLAY_MODE = 4

GET_SETTING_ILLUM = 1
GET_SETTING_BASIC = 2

def notify_command_on_off(category: int, enabled: bool) -> bytes:
    """cmd 43: subscribe (1) / unsubscribe (0) to a notification stream."""
    return build_frame(CMD_SET_NOTIFY_COMMAND_ON_OFF, bytes([
        category & 0xFF, 1 if enabled else 0,
    ]))

def set_main_unit_setting(setting_id: int, value: int, value2: int | None = None) -> bytes:
    payload = bytearray([setting_id & 0xFF, value & 0xFF])
    if value2 is not None:
        payload.append(value2 & 0xFF)
    return build_frame(CMD_SET_MAIN_UNIT_SETTING, bytes(payload))

def set_play_mode(mode: int, repeat: bool) -> bytes:
    return set_main_unit_setting(MAIN_SETTING_PLAY_MODE, mode, 1 if repeat else 0)

def get_main_unit_setting(kind: int = GET_SETTING_BASIC) -> bytes:
    return build_frame(CMD_GET_MAIN_UNIT_SETTING, bytes([kind & 0xFF]))

# Input selector ids, from RetMainUnitSettingsData
SELECTOR_CDDA_CDMP3 = 1
SELECTOR_INTERNAL_MEMORY = 2
SELECTOR_USB_A = 3
SELECTOR_USB_B = 4
SELECTOR_BLUETOOTH = 5
SELECTOR_FM = 6
SELECTOR_AM = 7
SELECTOR_AUX_1 = 8
SELECTOR_AUX_2 = 9
SELECTOR_OPTICAL = 10
SELECTOR_DAB = 11

SELECTOR_NAMES = {
    SELECTOR_CDDA_CDMP3: "CD",
    SELECTOR_INTERNAL_MEMORY: "Internal memory",
    SELECTOR_USB_A: "USB A",
    SELECTOR_USB_B: "USB B",
    SELECTOR_BLUETOOTH: "Bluetooth",
    SELECTOR_FM: "FM",
    SELECTOR_AM: "AM",
    SELECTOR_AUX_1: "AUX 1",
    SELECTOR_AUX_2: "AUX 2",
    SELECTOR_OPTICAL: "Optical",
    SELECTOR_DAB: "DAB",
}

@dataclass
class IllumSettings:
    on: bool
    music_sync: bool
    pattern: int

@dataclass
class MainUnitSettings:
    selector: int
    volume: int
    mute: bool
    apd: bool
    bt_standby: bool
    aux_level: int
    firmware: str

def parse_main_unit_setting(frame: bytes) -> IllumSettings | MainUnitSettings | None:
    """Parse response 173 / 174; the payload's first byte selects the shape."""
    payload = frame_payload(frame)
    if not payload:
        return None
    kind = payload[0]
    if kind == GET_SETTING_ILLUM and len(payload) >= 4:
        # RetMainUnitSettingsData tests != 0, not == 1, for these flags.
        return IllumSettings(
            on=u8(payload, 1) != 0,
            music_sync=u8(payload, 2) != 0,
            pattern=u8(payload, 3),
        )
    if kind == GET_SETTING_BASIC and len(payload) >= 9:
        return MainUnitSettings(
            selector=u8(payload, 1),
            volume=u8(payload, 2),
            mute=u8(payload, 3) != 0,
            apd=u8(payload, 4) != 0,
            bt_standby=u8(payload, 5) != 0,
            aux_level=u8(payload, 6),
            firmware=f"{u8(payload, 7)}.{u8(payload, 8):02d}",
        )
    return None

# --------------------------------------------------------------------------- #
# Battery: cmd 38 -> 166, cmd 41 -> 169, unsolicited 170
# --------------------------------------------------------------------------- #
BATTERY_MODE_AC = 1

@dataclass
class BatteryStatus:
    on_ac: bool
    charging: bool
    error: int
    percent: int

def get_battery_status() -> bytes:
    return build_frame(CMD_GET_BATTERY_STATUS)

def set_battery_notify(enabled: bool) -> bytes:
    return build_frame(CMD_SET_NOTIFY_BATTERY_STAT_ON_OFF, bytes([1 if enabled else 0]))

def parse_battery(frame: bytes) -> BatteryStatus | None:
    """Shared by response 166 and notification 170 (identical layout).

    ``RetBatteryStatus`` reads frame offsets 4..7, i.e. payload 0..3.
    """
    payload = frame_payload(frame)
    if len(payload) < 4:
        return None
    return BatteryStatus(
        on_ac=u8(payload, 0) == BATTERY_MODE_AC,
        charging=u8(payload, 1) == 1,
        error=u8(payload, 2),
        percent=u8(payload, 3),
    )

# --------------------------------------------------------------------------- #
# cmd 7 source-switch payloads, keyed by remote layout 0..17.
# A layout with no entry has no such button.  Extracted verbatim from
# RemoconButtonItem: the application's on-screen remote sends exactly these to
# change the main source, and this is the fallback when the unit rejects
# cmd 18 with "invalid selector" (because that layout has no such input).
# --------------------------------------------------------------------------- #
_SOURCE_BLUETOOTH = {t: (0x00, 0xA5) for t in
                     (1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17)}
_SOURCE_USB = {0: (0x1C, 0xCB)}
_SOURCE_USB.update({t: (0x00, 0x84) for t in
                    (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13)})
_SOURCE_CD = {0: (0x0A, 0x0A), 1: (0x00, 0x94), 4: (0x00, 0xA3),
              6: (0x00, 0x94)}
_SOURCE_AUX = {3: (0x00, 0x9A)}
_SOURCE_RADIO = {t: (0x04, 0xA4) for t in
                 (0, 1, 2, 4, 6, 7, 8, 9, 10, 11, 12, 13)}
_SOURCE_RADIO[5] = (0x00, 0x94)

SOURCE_BUTTONS: dict[str, dict[int, tuple[int, int]]] = {
    "Bluetooth": _SOURCE_BLUETOOTH,
    "USB A": _SOURCE_USB,
    "CD": _SOURCE_CD,
    "AUX 1": _SOURCE_AUX,
    "FM": _SOURCE_RADIO,
}


def source_code(name: str, layout: int) -> tuple[int, int] | None:
    """The cmd 7 keystroke that selects ``name`` on this remote layout."""
    payload = SOURCE_BUTTONS.get(name, {}).get(layout)
    return tuple(payload) if payload else None


# --------------------------------------------------------------------------- #
# Input selection (cmd 18 -> 146)
# --------------------------------------------------------------------------- #

def set_selector_change(selector: int) -> bytes:
    """Type2RemoconFragment L399: {selector & 0xFF}."""
    return build_frame(CMD_SET_SELECTOR_CHANGE, bytes([selector & 0xFF]))

# --------------------------------------------------------------------------- #
# DJ effects (cmd 39 -> 167, changed with cmd 7 machine bit 0x01)
# --------------------------------------------------------------------------- #
DJ_EFFECT_OFF = (0x01, 0x82)
DJ_SELECT_PHASER = (0x01, 0x85)
DJ_SELECT_FILTER = (0x01, 0x86)
DJ_SELECT_SOUND_CHOPPER = (0x01, 0x87)
DJ_SELECT_ELECTRO_ECHO = (0x01, 0x88)
DJ_SELECT_PITCH_SHIFTER = (0x01, 0x89)
DJ_SELECT_HARMONIZER = (0x01, 0x8A)
DJ_LEVEL_UP = (0x01, 0x83)
DJ_LEVEL_DOWN = (0x01, 0x84)

# Effect index inside a level step (DJEffectFragment.checkValidButton)
DJ_EFFECT_NONE = -1
DJ_EFFECT_PHASER = 1
DJ_EFFECT_FILTER = 2
DJ_EFFECT_SOUND_CHOPPER = 3
DJ_EFFECT_ELECTRO_ECHO = 4
DJ_EFFECT_PITCH_SHIFTER = 5
DJ_EFFECT_HARMONIZER = 6

# Response 167 level limits; the payload offsets live in parse_dj_effect.
DJ_LEVEL_MAX = 9           # phaser / filter / chopper / echo
DJ_SEMITONE_MAX = 24

DJ_SELECT_CODES = {
    DJ_EFFECT_PHASER: DJ_SELECT_PHASER,
    DJ_EFFECT_FILTER: DJ_SELECT_FILTER,
    DJ_EFFECT_SOUND_CHOPPER: DJ_SELECT_SOUND_CHOPPER,
    DJ_EFFECT_ELECTRO_ECHO: DJ_SELECT_ELECTRO_ECHO,
    DJ_EFFECT_PITCH_SHIFTER: DJ_SELECT_PITCH_SHIFTER,
    DJ_EFFECT_HARMONIZER: DJ_SELECT_HARMONIZER,
}

@dataclass
class DjEffectState:
    supported: bool
    phaser: int
    filter: int
    sound_chopper: int
    electro_echo: int
    pitch_shifter: int
    harmonizer: int
    enabled: int            # raw bitmask

    @property
    def active_effect(self) -> int:
        for effect in (DJ_EFFECT_PHASER, DJ_EFFECT_FILTER, DJ_EFFECT_SOUND_CHOPPER,
                       DJ_EFFECT_ELECTRO_ECHO, DJ_EFFECT_PITCH_SHIFTER,
                       DJ_EFFECT_HARMONIZER):
            if self.enabled & (1 << (effect - 1)):
                return effect
        return DJ_EFFECT_NONE

    @property
    def active_name(self) -> str:
        return DJ_EFFECT_NAMES.get(self.active_effect, "off")

    def level(self, effect: int) -> int:
        return {
            DJ_EFFECT_PHASER: self.phaser,
            DJ_EFFECT_FILTER: self.filter,
            DJ_EFFECT_SOUND_CHOPPER: self.sound_chopper,
            DJ_EFFECT_ELECTRO_ECHO: self.electro_echo,
            DJ_EFFECT_PITCH_SHIFTER: self.pitch_shifter,
            DJ_EFFECT_HARMONIZER: self.harmonizer,
        }.get(effect, 0)

DJ_EFFECT_NAMES = {
    DJ_EFFECT_PHASER: "phaser",
    DJ_EFFECT_FILTER: "filter",
    DJ_EFFECT_SOUND_CHOPPER: "sound chopper",
    DJ_EFFECT_ELECTRO_ECHO: "electro echo",
    DJ_EFFECT_PITCH_SHIFTER: "pitch shifter",
    DJ_EFFECT_HARMONIZER: "harmonizer",
}

def _code(table, index, what):
    """Index a lookup table, failing loudly instead of sending a wrong code."""
    try:
        return table[index]
    except (KeyError, IndexError):
        raise ValueError(f"{what} {index!r} is out of range") from None


def get_dj_effect() -> bytes:
    """cmd 39 has an empty payload: ``AA 27 00 00 2F``."""
    return build_frame(CMD_GET_DJ_EFFECT)

def parse_dj_effect(frame: bytes) -> DjEffectState | None:
    payload = frame_payload(frame)
    if len(payload) < 8:
        return None
    # RetDjEffect.setupData reads frame offsets 4..11, i.e. payload 0..7.
    return DjEffectState(
        supported=u8(payload, 0) != 2,
        phaser=u8(payload, 1),
        filter=u8(payload, 2),
        sound_chopper=u8(payload, 3),
        electro_echo=u8(payload, 4),
        pitch_shifter=u8(payload, 5),
        harmonizer=u8(payload, 6),
        enabled=u8(payload, 7),
    )

def dj_select(effect: int) -> bytes:
    return remocon_frame(*_code(DJ_SELECT_CODES, effect, "DJ effect"))

def dj_level_step(up: bool) -> bytes:
    """The unit only understands +/-1 steps, there is no absolute set."""
    return remocon_frame(*(DJ_LEVEL_UP if up else DJ_LEVEL_DOWN))

def dj_off() -> bytes:
    return remocon_frame(*DJ_EFFECT_OFF)

# --------------------------------------------------------------------------- #
# Karaoke (cmd 36 -> 164, changed with cmd 7 machine bit 0x01)
# --------------------------------------------------------------------------- #
KARAOKE_MASTER_OFF = (0x01, 0x52)          # "all effects off"

# Vocal cancel: value -> cmd 7 code byte
KARAOKE_VOCAL_CANCEL_CODES = [0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x7F]

KARAOKE_ECHO_CODES = list(range(0x59, 0x5E))       # 0..4
KARAOKE_KEY_CODES = list(range(0x5E, 0x6B))        # index 0..12 = -6..+6
KARAOKE_TEMPO_CODES = list(range(0x6B, 0x70))      # 0..4 = -2..+2
KARAOKE_BGM_CODES = list(range(0x70, 0x74))        # 0..3
KARAOKE_MIC_EQ_CODES = [0x74, 0x75]                # 0 singing, 1 speech

KARAOKE_NOT_SUPPORTED = 2

KARAOKE_VOCAL_CANCEL_NAMES = {
    0: "off", 1: "cancel 1", 2: "cancel 2", 3: "cancel 3",
    4: "cancel L", 5: "cancel R", 6: "cancel L+R",
}
KARAOKE_MIC_EQ_NAMES = {0: "singing", 1: "speech"}

@dataclass
class KaraokeState:
    supported: bool
    vocal_cancel: int
    echo: int
    key_control: int        # 0..12, 6 = 0
    tempo: int              # 0..4, 2 = 0
    bgm: int
    mic_eq: int
    support: int            # bitmask, see RetKaraokeEffect.isEnable*

    @property
    def key_semitones(self) -> int:
        return self.key_control - 6

    @property
    def tempo_steps(self) -> int:
        return self.tempo - 2

    def supports(self, bit: int) -> bool:
        return bool(self.support & bit)

def get_karaoke_effect() -> bytes:
    """cmd 36 has an empty payload: ``AA 24 00 00 32``."""
    return build_frame(CMD_GET_KARAOKE_EFFECT)

def parse_karaoke_effect(frame: bytes) -> KaraokeState | None:
    payload = frame_payload(frame)
    if len(payload) < 8:
        return None
    # RetKaraokeEffect.setupData reads frame offsets 4..11, i.e. payload 0..7.
    return KaraokeState(
        supported=u8(payload, 0) != KARAOKE_NOT_SUPPORTED,
        vocal_cancel=u8(payload, 1),
        echo=u8(payload, 2),
        key_control=u8(payload, 3),
        tempo=u8(payload, 4),
        bgm=u8(payload, 5),
        mic_eq=u8(payload, 6),
        support=u8(payload, 7),
    )

def karaoke_master_off() -> bytes:
    return remocon_frame(*KARAOKE_MASTER_OFF)

def karaoke_vocal_cancel(value: int) -> bytes:
    return remocon_frame(0x01, _code(KARAOKE_VOCAL_CANCEL_CODES, value,
                                     "vocal cancel"))

def karaoke_echo(level: int) -> bytes:
    """level 0..4"""
    return remocon_frame(0x01, _code(KARAOKE_ECHO_CODES, level, "echo level"))

def key_control(index: int) -> bytes:
    """index 0..12, 6 = 0 semitones (range -6..+6)."""
    return remocon_frame(0x01, _code(KARAOKE_KEY_CODES, index, "key index"))

def karaoke_tempo(index: int) -> bytes:
    """index 0..4, 2 = 0 (range -2..+2)."""
    return remocon_frame(0x01, _code(KARAOKE_TEMPO_CODES, index, "tempo index"))

def karaoke_bgm(level: int) -> bytes:
    """level 0..3"""
    return remocon_frame(0x01, _code(KARAOKE_BGM_CODES, level, "BGM level"))

def karaoke_mic_eq(mode: int) -> bytes:
    """0 = singing, 1 = speech"""
    return remocon_frame(0x01, _code(KARAOKE_MIC_EQ_CODES, mode, "mic EQ mode"))

# --------------------------------------------------------------------------- #
# Sound set (cmd 20 -> 148) and the cmd 7 codes that change it
# --------------------------------------------------------------------------- #
def get_soundset() -> bytes:
    """cmd 20 has an empty payload: ``AA 14 00 00 42``."""
    return build_frame(CMD_GET_SOUNDSET)

@dataclass
class SoundSet:
    bass: int          # 0..8, 4 = 0 dB
    mid: int           # 0..8, 4 = 0 dB
    treble: int        # 0..8, 4 = 0 dB
    preset: int        # 0..32
    volume: int        # 0..50
    surround: int      # 0/1
    dbass: int         # 0 = off, 1..6 = level
    dbass_beat: int    # 0/1

    @property
    def bass_db(self) -> int:
        return self.bass - 4

    @property
    def mid_db(self) -> int:
        return self.mid - 4

    @property
    def treble_db(self) -> int:
        return self.treble - 4

    @property
    def preset_name(self) -> str:
        return EQ_PRESET_NAMES.get(self.preset, f"preset {self.preset}")

def parse_soundset(frame: bytes) -> SoundSet | None:
    """Response 148: eight bytes, no leading result byte of its own (bass is
    payload[0])."""
    payload = frame_payload(frame)
    if len(payload) < 8:
        return None
    return SoundSet(
        bass=u8(payload, 0),
        mid=u8(payload, 1),
        treble=u8(payload, 2),
        preset=u8(payload, 3),
        volume=u8(payload, 4),
        surround=u8(payload, 5),
        dbass=u8(payload, 6),
        dbass_beat=u8(payload, 7),
    )

# GET index -> name (PresetEQFragment.setMap / RetSoundSet.RESULT_PRESET_*)
EQ_PRESET_NAMES = {
    0: "Heavy", 1: "Soft", 2: "Clear", 3: "Vocal", 4: "Flat",
    5: "Rock", 6: "Pop", 7: "Afrobeat", 8: "Arabic", 9: "Persian",
    10: "India bass", 11: "Dangdut", 12: "Malay pop", 13: "Electronica",
    14: "Reggaeton", 15: "Salsa", 16: "Samba", 17: "Cumbia", 18: "Forro",
    19: "Funk", 20: "Sertaneio", 21: "Axe", 22: "MPB", 23: "Football",
    24: "Karaoke", 25: "Voice ex1", 26: "Music", 27: "BGM", 28: "Cinema",
    29: "Night", 30: "Sports", 31: "TV", 32: "Standard",
}

# SET code (cmd 7, machine bit 0x01) per preset index.  The SET space differs
# from the GET space and is not monotonic: SoundControlRemocon maps names, not
# indices, so 15..19 jump around (salsa 34, samba 37, cumbia 33, forro 35,
# funk 36).
EQ_PRESET_SET_CODES = {
    0: 0x30, 1: 0x31, 2: 0x32, 3: 0x33, 4: 0x34, 5: 0x1D, 6: 0x1E,
    7: 0x2A, 8: 0x2B, 9: 0x2C, 10: 0x2D, 11: 0x2E, 12: 0x2F, 13: 0x1F,
    14: 0x20, 15: 0x22, 16: 0x25, 17: 0x21, 18: 0x23, 19: 0x24,
    20: 0x26, 21: 0x27, 22: 0x28, 23: 0x29, 24: 0x35, 25: 0x48,
    26: 0x4A, 27: 0x4B, 28: 0x4C, 29: 0x4D, 30: 0x4E, 31: 0x4F,
    32: 0x50,
}

EQ_LEVEL_MIN = 0        # -4 dB
EQ_LEVEL_MAX = 8        # +4 dB

# cmd 7 sound code blocks (machine bit 0x01)
EQ_BASS_SET_BASE = 0x00        # 0..8  -> level index 8..0 (inverted!)
EQ_MID_SET_BASE = 0x09         # 9..17
EQ_TREBLE_SET_BASE = 0x12      # 18..26
SURROUND_ON_CODE = 0x1B
SURROUND_OFF_CODE = 0x1C
DBASS_SET_OFF = 0x36           # 54..60 = off, level1..6
DBASS_SET_BASE = 0x37          # 55 -> level 1
DBASS_BEAT_ON = 0x42
DBASS_BEAT_OFF = 0x43

def eq_band_set(band: int, level: int) -> bytes:
    """band 0 bass, 1 mid, 2 treble; level 0..8 (4 = 0 dB).

    The SET code runs inverted against the GET value:
    ``code = base + (8 - level)`` where base is 0 / 9 / 18.
    """
    if band not in (0, 1, 2):
        raise ValueError("band must be 0, 1 or 2")
    level = max(EQ_LEVEL_MIN, min(EQ_LEVEL_MAX, level))
    bases = (EQ_BASS_SET_BASE, EQ_MID_SET_BASE, EQ_TREBLE_SET_BASE)
    return remocon_frame(0x01, bases[band] + (8 - level))

def surround_set(enabled: bool) -> bytes:
    return remocon_frame(0x01, SURROUND_ON_CODE if enabled else SURROUND_OFF_CODE)

def eq_preset_set(preset: int) -> bytes:
    return remocon_frame(0x01, _code(EQ_PRESET_SET_CODES, preset, "EQ preset"))

def dbass_set(level: int) -> bytes:
    """0 = off, 1..6 = level 1..6."""
    if level <= 0:
        return remocon_frame(0x01, DBASS_SET_OFF)
    return remocon_frame(0x01, min(DBASS_SET_BASE + level - 1, 0x3C))

def dbass_beat_set(enabled: bool) -> bytes:
    return remocon_frame(0x01, DBASS_BEAT_ON if enabled else DBASS_BEAT_OFF)

# --------------------------------------------------------------------------- #
# Absolute volume (cmd 40 SetCustomCommand -> 168)
# --------------------------------------------------------------------------- #
def set_custom_volume(volume: int, going_down: bool) -> bytes:
    """cmd 40 on the new-BT-module models; payload is [1, volume, dir].

    ``VolumeControlFragment`` only ever sends sub-id 1 and the volume value is
    computed *after* the +/-1 step, so this is an absolute target.
    """
    return build_frame(CMD_SET_CUSTOM_COMMAND, bytes([
        0x01, volume & 0xFF, 0x01 if going_down else 0x00,
    ]))

# --------------------------------------------------------------------------- #
# Remote control keystrokes (cmd 7) that the integration exposes as buttons
# --------------------------------------------------------------------------- #
# Group 0x00 / 0x1C / 0x04 / 0x14 codes shared by every remote layout.
RC_POWER = (0x1C, 0x3D)
RC_PLAY_PAUSE = (0x1C, 0x06)
RC_STOP = (0x1C, 0x00)
RC_SKIP_REW = (0x1C, 0x49)
RC_SKIP_FWD = (0x1C, 0x4A)
RC_VOLUME_UP = (0x00, 0x20)
RC_VOLUME_DOWN = (0x00, 0x21)
RC_MUTE = (0x00, 0x32)
RC_DISPLAY = (0x1C, 0x55)
RC_DIMMER = (0x1C, 0x97)
RC_SLEEP = (0x1C, 0x96)
RC_SETUP = (0x1C, 0xB5)

@dataclass
class DeviceStatus:
    protocol_version: int
    model_id: int
    region: int
    selector: int
    media_id: int
    jukebox_status: int
    total_music: int
    reserved_music: int
    playing_music_id: int

def parse_device_status(frame: bytes) -> DeviceStatus | None:
    """Response 129.  ``RetDeviceStatusData.STATUS`` walks the payload in
    order, so model id is payload byte 1."""
    payload = frame_payload(frame)
    if len(payload) < 11:
        return None
    return DeviceStatus(
        protocol_version=u8(payload, 0),
        model_id=u8(payload, 1),
        region=u8(payload, 2),
        selector=u8(payload, 3),
        media_id=u8(payload, 4),
        jukebox_status=u8(payload, 5),
        total_music=u16(payload, 6),
        reserved_music=u8(payload, 8),
        playing_music_id=u16(payload, 9),
    )

# --------------------------------------------------------------------------- #
# Playback state: response 151 and notification 159 share one layout
# --------------------------------------------------------------------------- #
PLAY_STATUS_PAUSE = 1
PLAY_STATUS_STOP = 2

PLAY_MODE_OFF = 0
PLAY_MODE_ONE_TRACK = 1
PLAY_MODE_ONE_ALBUM = 2
PLAY_MODE_RANDOM = 3
PLAY_MODE_ONE_ALBUM_RANDOM = 4

@dataclass
class PlayState:
    play_mode: int | None = None
    volume: int | None = None
    selector: int | None = None
    play_status: int | None = None
    repeat: int | None = None
    refresh: int | None = None
    jukebox: int | None = None
    usb: int | None = None
    file_name: str = ""

    @property
    def media_player_state(self) -> str:
        if self.play_status is None:
            return "IDLE"
        if self.play_status == PLAY_STATUS_STOP:
            return "IDLE"
        if self.play_status == PLAY_STATUS_PAUSE:
            return "PAUSED"
        return "PLAYING"

    @property
    def play_mode_name(self) -> str:
        if self.play_mode is None:
            return "Normal"
        if self.repeat and self.play_mode in (PLAY_MODE_OFF, PLAY_MODE_ONE_ALBUM):
            return "Repeat all"
        if self.play_mode == PLAY_MODE_ONE_TRACK:
            return "Repeat one"
        if self.play_mode == PLAY_MODE_ONE_ALBUM_RANDOM:
            return "Random one"
        if self.play_mode == PLAY_MODE_RANDOM:
            return "Random"
        return "Normal"

def _parse_play_state(frame: bytes) -> PlayState | None:
    """``RetGeneralStatus`` and ``RetNotifyLatestConditionData`` are byte for
    byte the same: playMode, volume, selector, playStatus, repeat, refresh,
    jukebox, usb then a 32 byte UTF-8 file name."""
    payload = frame_payload(frame)
    if len(payload) < 8:
        return None
    return PlayState(
        play_mode=u8(payload, 0),
        volume=u8(payload, 1),
        selector=u8(payload, 2),
        play_status=u8(payload, 3),
        repeat=u8(payload, 4),
        refresh=u8(payload, 5),
        jukebox=u8(payload, 6),
        usb=u8(payload, 7),
        file_name=ascii_string(payload, 8, 32),
    )

def parse_general_status(frame: bytes) -> PlayState | None:
    if frame_command(frame) != RES_GENERAL_STATUS:
        return None
    return _parse_play_state(frame)

def parse_latest_condition(frame: bytes) -> PlayState | None:
    if frame_command(frame) != NOTIFY_LATEST_CONDITION:
        return None
    return _parse_play_state(frame)

# --------------------------------------------------------------------------- #
# Generic helpers used by the integration
# --------------------------------------------------------------------------- #
# Request command id -> the response id that answers it.  The read-before-write
# queue is keyed on the request, while replies arrive under a different id
# (cmd 39 is answered by 167, cmd 36 by 164, ...), so a pending follow-up can
# only be released through this table.
REQUEST_RESPONSE = {
    CMD_GET_DEVICE_STATUS: RES_DEVICE_STATUS,
    CMD_GET_JBBT_DEVICE_TYPE: RES_JBBT_DEVICE_TYPE,
    CMD_SET_ILLUM_PARAM: RES_ILLUM_PARAM,
    CMD_SET_SELECTOR_CHANGE: RES_SELECTOR_CHANGE,
    CMD_GET_SOUNDSET: RES_SOUNDSET,
    CMD_GET_GENERAL_STATUS: RES_GENERAL_STATUS,
    CMD_SET_EVENT_STATUS: RES_EVENT_STATUS,
    CMD_GET_KARAOKE_EFFECT: RES_KARAOKE_EFFECT,
    CMD_GET_BATTERY_STATUS: RES_BATTERY_STATUS,
    CMD_GET_DJ_EFFECT: RES_DJ_EFFECT,
    CMD_SET_CUSTOM_COMMAND: RES_CUSTOM_COMMAND,
    CMD_SET_NOTIFY_BATTERY_STAT_ON_OFF: RES_NOTIFY_BATTERY_STAT_ON_OFF,
    CMD_SET_NOTIFY_COMMAND_ON_OFF: RES_NOTIFY_COMMAND_ON_OFF,
    CMD_SET_MAIN_UNIT_SETTING: RES_SET_MAIN_UNIT_SETTING,
    CMD_GET_MAIN_UNIT_SETTING: RES_GET_MAIN_UNIT_SETTING,
}

RESPONSE_TO_REQUEST = {response: request
                       for request, response in REQUEST_RESPONSE.items()}

_NOTIFY_CATEGORY_CONSTS = {"NOTIFY_CATEGORY_ILLUM", "NOTIFY_CATEGORY_DEVICE"}

COMMAND_NAMES = {
    value: name
    for name, value in globals().items()
    if (name.startswith("CMD_") or name.startswith("RES_")
        or name.startswith("NOTIFY_"))
    and name not in _NOTIFY_CATEGORY_CONSTS
}

def describe(frame: bytes) -> str:
    if len(frame) < 5:
        return f"<truncated frame {frame.hex()}>"
    name = COMMAND_NAMES.get(frame_command(frame), f"0x{frame_command(frame):02X}")
    return f"{name}({frame_command(frame)}) payload={frame_payload(frame).hex()}"

__all__ = [name for name in dir() if not name.startswith("_")]
