# MAX Juke for Home Assistant

A Home Assistant integration for Panasonic MAX Juke speakers (SC-UA7/UA70/UA90,
AKX, C-MAX, T-MAX and MAX series) over Bluetooth.

The speaker protocol was reconstructed from the decompiled
`MAX.Juke.ver.1.9.11.build.19112` application. Nothing here talks to a cloud
service: the only connection is a single RFCOMM/SPP socket to the speaker.

## What it does

- Opens one RFCOMM/SPP link to the speaker
  (`00001101-0000-1000-8000-00805F9B34FB`).
- Replays the application's start-up sequence: device status, operation mode,
  general status, main unit settings (basic and illumination), sound set, DJ
  and karaoke effects, and battery.
- Registers the last known state with `SetEventStatus` and enables
  `NotifyLatestConditionStart`, so the speaker pushes changes itself instead of
  relying on polling.
- Exposes 49 entities, including a native `media_player`.

Linux only: RFCOMM sockets do not exist on Windows or macOS, so every
connection attempt there fails.

## Installation

### Manual

1. Copy `custom_components/maxjuke/` into `<config>/custom_components/maxjuke/`.
2. Restart Home Assistant.
3. **Settings → Devices & services → Add integration → MAX Juke**.

### HACS

1. HACS → Integrations → menu (⋮) → **Custom repositories**.
2. Add this repository URL, category **Integration**.
3. Install **MAX Juke** and restart Home Assistant.
4. Add the integration as above.

## Configuration

| Field | Meaning |
|---|---|
| `name` | Friendly name of the device. |
| `address` | Bluetooth MAC of the speaker, `AA:BB:CC:DD:EE:FF`. |
| `channel` | RFCOMM channel. `0` scans the known channels automatically; set a fixed one if auto detection fails. |
| `poll_interval` | Seconds between status refreshes (default 10). |
| `volume_method` | `auto` (recommended), `step` or `absolute`. |

Poll interval, channel and volume method can be changed later under the
integration's **Options**.

Find the address with `bluetoothctl devices` on the Home Assistant host. The
configuration flow opens a short test connection, so the speaker has to be
powered on while you set it up.

## Entities

Entity ids follow the device name, for example `number.max_juke_volume` and
`button.max_juke_power`.

**Media player** — one native `media_player` with play/pause, stop,
previous/next, volume, mute, source selection and the EQ preset as sound mode.
Power is the separate **Power** button: the unit only has a toggle, so the card
deliberately does not offer turn on/off.

**Numbers (10)** — volume (0–50), bass/mid/treble (−4…+4 dB), D.Bass (0–6),
DJ level, karaoke echo/key/tempo, illumination pattern.

**Selects (8)** — input, play mode, EQ preset (33 presets), DJ effect, vocal
cancel, BGM, mic EQ, illumination color.

**Switches (5)** — mute, surround, D.Bass beat, illumination on, music sync.

**Buttons (15)** — power, play/pause, stop, previous, next, volume up/down,
display, dimmer, sleep, setup, illumination brighter/dimmer, mute toggle and
karaoke all effects off.

**Light (1)** — RGB illumination. The unit has no brightness field, so
the brightness slider dims by scaling the RGB value that is sent. Note that the
AKX families select their colour and switch illumination off with remote
keystrokes rather than the RGB command, so the light entity is only guaranteed
on the Type6 / T-MAX / Max2020 families; the unit answers with a refusal
elsewhere.

**Sensors (6) and binary sensors (3)** — battery percentage, charging, AC power,
play state, now playing, firmware, operation mode, plus diagnostics.

## How the volume method is chosen

Old Bluetooth modules only accept `volume_up` / `volume_down` keystrokes
(command 7). Newer modules (AKX320 / AKX520 / AKX730 / AKX930, MAX3600)
accept the new value instead (command 40, payload
`[0x01, volume, direction]`). The integration reads the model id from the
device status and picks the right one; set `volume_method` to `step` or
`absolute` to force it.

Neither method jumps. Like the application, the integration walks to the target
one step at a time (60 ms apart, with the stepped value on command 40 models),
then reads the sound set back to confirm. While a walk runs, stale pushes and
poll replies are ignored, so the slider goes to the value you picked and stays
there. A slider drag, or several quick presses of volume up/down, collapses into
one walk towards the latest value. If the unit ends up somewhere else (a lost
step), the walk repeats from the value it reported.

## Protocol notes

Frame: `AA | cmd | len16-BE | payload | checksum`, with
`checksum = (-(sum of the preceding bytes)) & 0xFF`.

The first payload byte of a response is the result code. Commands used by the
integration: `1→129` device status, `13→141` operation mode, `18→146` input
selector, `20→148` sound set, `23→151` general status, `25→153` event
registration, `32` notification on, `36→164` karaoke, `38→166` battery,
`39→167` DJ effect, `40→168` absolute volume, `41→169` battery notifications,
`43/44/45→171/172/173/174` main unit settings, `7` remote control code,
`9→137` illumination, `159` state notification.

## Troubleshooting

**`That is not a Bluetooth address`** — the form expects `AA:BB:CC:DD:EE:FF`.

**`input change refused: invalid input`** — the unit says it has no such
input. The integration then retries once with the cmd 7 keystroke that this
model's remote layout uses (Bluetooth `00 A5`, USB `00 84`, CD `00 94`,
AUX `00 9A`, radio `04 A4`); the log names the model and layout it picked.
If the retry is also refused, the input really does not exist on your model —
pick another one from the select.

**`no RFCOMM channel accepted`** — the channel that worked once is remembered
for reconnects, so a full scan only happens on the first connection. If it
keeps failing, set `channel` to `1`, then `2`, `3` and so
on. The channel lives in the device's SDP record, which the application
resolves but this integration scans for. The scan is capped: 20 seconds while
the config form is open, 30 seconds for the background reconnect.

**`socket(AF_BLUETOOTH): Operation not permitted`** — the Home Assistant
container cannot open Bluetooth sockets. Allow that capability for the core
container and restart Home Assistant.

**Connects but nothing updates** — enable debug logging for
`custom_components.maxjuke` and watch for `rx` lines.

**The speaker only accepts one SPP client** — close the phone application and
restart the integration.

## Tests

Four self-checks, all free of any dependency:

```bash
python tests/selftest_protocol.py   # framing, builders, parsers
python tests/selftest_rfcomm.py     # address, channel scan, budgets
python tests/selftest_device.py     # state decoding and command routing
python tests/selftest_poweroff.py   # power loss, reconnect, clean shutdown
```

All four register `custom_components/maxjuke` as a plain package, so they run
without Home Assistant installed.

## Repository layout

| Path | What it is |
|---|---|
| `custom_components/maxjuke/protocol.py` | Framing, command builders and response parsers. |
| `custom_components/maxjuke/rfcomm.py` | RFCOMM client: CPython `AF_BLUETOOTH` with a raw-libc fallback. |
| `custom_components/maxjuke/device.py` | The connected speaker: state decoding and command routing. |
| `custom_components/maxjuke/entity.py` | Base entity that follows the device. |
| `custom_components/maxjuke/media_player.py` … | One file per entity platform. |
| `tests/` | Self-checks for the protocol and device layers. |
