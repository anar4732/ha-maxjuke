"""Self-check for the RFCOMM transport.

Covers the parts the other tests never touch: address validation, the channel
scan honouring the stop signal and the time budget, and the error type
``create_transport`` reports when no transport can work at all.

Run with:  python tests/selftest_rfcomm.py
"""

from __future__ import annotations

import importlib
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "maxjuke"

if "maxjuke" not in sys.modules:
    package = types.ModuleType("maxjuke")
    package.__path__ = [str(COMPONENT)]
    sys.modules["maxjuke"] = package

rfcomm = importlib.import_module("maxjuke.rfcomm")

failures: list[str] = []


def check(label: str, actual, expected) -> None:
    if actual != expected:
        failures.append(f"{label}: expected {expected!r}, got {actual!r}")


def expect_error(label: str, exc_type, call) -> None:
    try:
        call()
    except exc_type:
        return
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{label}: expected {exc_type.__name__}, got {exc!r}")
        return
    failures.append(f"{label}: expected {exc_type.__name__}, nothing raised")


# --- address validation ----------------------------------------------------
for good, expected in (("AA:BB:CC:DD:EE:FF", [0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF]),
                       ("00:11:22:33:44:55", [0x00, 0x11, 0x22, 0x33, 0x44, 0x55])):
    check(f"address {good}",
          rfcomm._StdlibTransport._parse_address(good), expected)

for bad in ("", "nope", "AA:BB:CC:DD:EE", "AA:BB:CC:DD:EE:FF:11",
            "GG:BB:CC:DD:EE:FF"):
    expect_error(f"reject {bad!r}", rfcomm.TransportError,
                 lambda b=bad: rfcomm._StdlibTransport._parse_address(b))

# --- channel selection -----------------------------------------------------
scan = rfcomm._StdlibTransport("AA:BB:CC:DD:EE:FF", 0, 1.0)
check("auto scan order", list(scan._channels()), list(rfcomm.DEFAULT_CHANNEL_ORDER))

fixed = rfcomm._StdlibTransport("AA:BB:CC:DD:EE:FF", 7, 1.0)
check("fixed channel", list(fixed._channels()), [7])

# --- stop signal -----------------------------------------------------------
def stopped() -> bool:
    return True


cancelled = rfcomm._StdlibTransport("AA:BB:CC:DD:EE:FF", 0, 1.0, stopped)
expect_error("stop cancels the scan", rfcomm.Aborted,
             lambda: list(cancelled._channels()))

# --- time budget -----------------------------------------------------------
expired = rfcomm._StdlibTransport("AA:BB:CC:DD:EE:FF", 0, 1.0, None,
                                  time.monotonic() - 1)
expect_error("expired budget cancels the scan", rfcomm.Aborted,
             lambda: list(expired._channels()))

# --- create_transport ------------------------------------------------------
started = time.monotonic()
expect_error("abandoned scan propagates", rfcomm.Aborted,
             lambda: rfcomm.create_transport("AA:BB:CC:DD:EE:FF", 0,
                                             connect_timeout=0.1,
                                             should_stop=stopped,
                                             total_budget=5.0))
check("abandoned scan is prompt",
      time.monotonic() - started < 2.0, True)

expect_error("bad address is rejected before any socket",
             rfcomm.TransportError,
             lambda: rfcomm.create_transport("not-an-address", 0,
                                             connect_timeout=0.1,
                                             total_budget=2.0))

# --- teardown --------------------------------------------------------------
def close_is_idempotent() -> None:
    transport = rfcomm._StdlibTransport("AA:BB:CC:DD:EE:FF", 1, 0.1)
    transport.close()
    transport.close()          # must not raise
    expect_error("send after close", rfcomm.TransportError,
                 lambda: transport.send(b"\x00"))


close_is_idempotent()


def main() -> int:
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for failure in failures:
            print("  -", failure)
        return 1
    print("all rfcomm checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
