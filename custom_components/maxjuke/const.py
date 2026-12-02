"""Constants for the MAX Juke integration."""

from __future__ import annotations

DOMAIN = "maxjuke"

DEFAULT_NAME = "MAX Juke"
DEFAULT_CHANNEL = 0
DEFAULT_POLL_INTERVAL = 10
DEFAULT_VOLUME_METHOD = "auto"

CONF_ADDRESS = "address"
CONF_CHANNEL = "channel"
CONF_POLL_INTERVAL = "poll_interval"
CONF_VOLUME_METHOD = "volume_method"

VOLUME_METHODS = ["auto", "step", "absolute"]

# Models whose Bluetooth module takes the absolute volume command (cmd 40)
# instead of the +/-1 keystrokes.  CheckModelUtil.isNewBTModuleModel.
NEW_BT_MODULE_MODELS = frozenset({57, 58, 66, 67, 68})

# CheckModelUtil.SINGLE_USB_DEVICE - these label the single port "USB" (id 4)
# instead of offering USB A and USB B separately.
SINGLE_USB_DEVICES = frozenset({31, 33, 34, 40, 41, 42, 43, 44, 52, 55, 56,
                                59, 60, 61, 64, 65, 69})

# CheckModelUtil.INTERNAL_MEMORY_NOT_SUPPORT_DEVICE
NO_INTERNAL_MEMORY = frozenset({20, 27, 28, 29, 30, 31, 32, 33, 34, 35, 40, 41,
                                42, 43, 44, 46, 47, 49, 50, 52, 54, 55, 56, 57,
                                58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69})


def remocon_type(model_id: int, region: int = 0) -> int:
    """Remote layout index for a model, from SelectorPlayingFragment.onCreate.

    The layout decides which cmd 7 source keystrokes the unit understands, so
    getting it wrong means sending a code the unit ignores.
    """
    if model_id in (59, 64):
        return 9
    if model_id in (0, 1, 2, 4, 6, 7):
        return 0
    if model_id in (3, 5):
        return 1
    if model_id == 8:
        return 2
    if model_id == 9:
        return 3
    if model_id in (10, 11, 12):
        return 4
    if model_id == 13:
        return 5
    if model_id in (15, 16, 17, 18, 19, 21, 22, 23, 24, 25, 26, 36, 37, 38, 39,
                    51, 53):
        return 5
    if model_id in (20, 27, 35):
        return 2
    if model_id in (28, 29, 30):
        return 6
    if model_id in (31, 33, 34, 42, 43, 52, 54, 55, 56):
        return 9
    if model_id == 32:
        return 8 if region == 3 else (13 if region == 13 else 7)
    if model_id in (40, 41):
        return 10 if region in (1, 2, 3, 8, 14) else 11
    if model_id == 44:
        return 16
    if model_id in (45, 48):
        return 14
    if model_id in (46, 47, 49, 50):
        return 15 if region == 3 else 14
    return 0

MANUFACTURER = "Panasonic"

MODEL_NAMES = {
    0: "MAX770", 1: "MAX370", 2: "MAX170", 3: "MAX670", 4: "AKX78",
    5: "AKX79", 6: "AKX58", 7: "AKX38", 8: "AKX18", 9: "CMAX5",
    10: "VKX95", 11: "VKX65", 12: "VKX25", 13: "MAX8000", 15: "MAX6000",
    16: "MAX4000", 17: "AKX800", 18: "AKX600", 19: "AKX400", 20: "AKX200",
    21: "MAX9000", 22: "MAX7000", 23: "MAX5000", 24: "AKX880", 25: "AKX660",
    26: "AKX440", 27: "AKX220", 28: "AKX640", 29: "MAX4700", 30: "MAX8700",
    31: "AKX100", 32: "SC-UA7", 33: "UX102", 34: "UX100", 35: "AKX300",
    36: "AKX500", 37: "AKX700", 38: "AKX900", 39: "MAX5500", 40: "UA3",
    41: "UA4", 42: "CMAX1", 43: "CMAX2", 44: "UA30", 45: "SC-UA70",
    46: "SC-UA90", 47: "AKX710", 48: "AKX910", 49: "MAX3500", 50: "MAX6500",
    51: "AKX690", 52: "CMAX4", 53: "AKX510", 54: "AKX310", 55: "AKX110",
    56: "UX104", 57: "AKX320", 58: "AKX520", 59: "CMAX100", 60: "T-MAX10",
    61: "T-MAX20", 62: "T-MAX40", 63: "T-MAX50", 64: "CMAX50", 65: "T-MAX9",
    66: "AKX730", 67: "AKX930", 68: "MAX3600", 69: "T-MAX5",
}

PLAY_MODE_OPTIONS = ["Normal", "Repeat one", "Repeat all", "Random", "Random one"]

# HA select option -> (device playMode byte, repeat byte), from the app's
# getPlaymodeNewFormat table.
PLAY_MODE_PAIRS = {
    "Normal": (0, 0),
    "Repeat one": (1, 1),
    "Repeat all": (0, 1),
    "Random": (3, 0),
    "Random one": (4, 0),
}

INPUT_OPTIONS = [
    "Bluetooth", "USB A", "USB B", "CD", "FM", "AM", "AUX 1", "AUX 2",
    "Optical", "DAB", "Internal memory",
]

DJ_EFFECT_OPTIONS = [
    "off", "phaser", "filter", "sound chopper", "electro echo",
    "pitch shifter", "harmonizer",
]

KARAOKE_VOCAL_CANCEL_OPTIONS = [
    "off", "cancel 1", "cancel 2", "cancel 3", "cancel L", "cancel R",
    "cancel L+R",
]

KARAOKE_BGM_OPTIONS = ["off", "BGM 1", "BGM 2", "BGM 3"]
KARAOKE_MIC_EQ_OPTIONS = ["singing", "speech"]
ILLUM_COLOR_OPTIONS = ["off", "auto", "color 1", "color 2", "color 3"]
