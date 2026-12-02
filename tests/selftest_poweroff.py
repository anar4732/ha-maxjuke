"""Power-loss behaviour check for the MAX Juke device layer.

Simulates the speaker being switched off while connected: the transport starts
failing, the integration must mark itself unavailable, must not blow up when a
command is sent in that window, must come back on its own once the speaker
returns, and must shut down cleanly.

Run with:  python tests/selftest_poweroff.py
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "maxjuke"

if "maxjuke" not in sys.modules:
    package = types.ModuleType("maxjuke")
    package.__path__ = [str(COMPONENT)]
    sys.modules["maxjuke"] = package

device_module = importlib.import_module("maxjuke.device")
rfcomm = importlib.import_module("maxjuke.rfcomm")
protocol = device_module.protocol
MaxJukeDevice = device_module.MaxJukeDevice
TransportError = rfcomm.TransportError

failures: list[str] = []


def check(label: str, actual, expected) -> None:
    if actual != expected:
        failures.append(f"{label}: expected {expected!r}, got {actual!r}")


class PowerCutTransport:
    """Stays quiet for ``alive`` reads, then behaves as if the speaker died."""

    def __init__(self, alive: int) -> None:
        self.alive = alive
        self.reads = 0
        self.closed = False
        self.sent: list[bytes] = []

    def send(self, data: bytes) -> None:
        if self.closed:
            raise TransportError("socket closed")
        self.sent.append(bytes(data))

    def recv(self, size: int, timeout: float = 1.0) -> bytes:
        self.reads += 1
        if self.reads > self.alive:
            time.sleep(timeout)
            raise TransportError("connection reset by peer")
        time.sleep(0.02)
        return b""

    def close(self) -> None:
        self.closed = True


class FakeHass:
    def __init__(self, loop) -> None:
        self.loop = loop
        self.tasks = []

    def async_add_executor_job(self, func, *args):
        return self.loop.run_in_executor(None, func, *args)

    def async_create_task(self, coro):
        task = self.loop.create_task(coro)
        self.tasks.append(task)
        return task


async def wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return False


async def run() -> None:
    hass = FakeHass(asyncio.get_running_loop())
    device = MaxJukeDevice(hass, "AA:BB:CC:DD:EE:FF", poll_interval=1000)
    device.name = "Test speaker"

    created: list[PowerCutTransport] = []

    def fake_create_transport(address, channel=0, connect_timeout=2.0,
                              should_stop=None, total_budget=30.0):
        # first link: dies on the third read, every later link stays up
        alive = 3 if not created else 10_000
        transport = PowerCutTransport(alive)
        created.append(transport)
        return transport

    original = device_module.create_transport
    device_module.create_transport = fake_create_transport
    try:
        # ---------------------------------------------------------- come up
        device.start()
        check("connected after start",
              await wait_for(lambda: device.connected), True)
        check("a link was opened", len(created) >= 1, True)

        # Availability flips happen on the reader thread; listeners must still
        # be called on the event loop, because entities write their state there.
        main_thread = threading.get_ident()
        threads_seen: list[int] = []
        remove = device.add_listener(
            lambda: threads_seen.append(threading.get_ident()))

        # ------------------------------------------------------- power loss
        check("marked unavailable after the link died",
              await wait_for(lambda: not device.connected), True)
        await asyncio.sleep(0.3)
        check("listener fired during the outage", len(threads_seen) > 0, True)
        check("listener stayed on the event loop",
              set(threads_seen), {main_thread})
        remove()

        # entities read `available` through this flag
        check("entity availability flag", device.connected, False)

        # a command arriving in the outage window must not raise
        try:
            await device.send(protocol.remocon_frame(*protocol.RC_PLAY_PAUSE))
            await device.set_volume(30)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"command during outage raised {exc!r}")

        # --------------------------------------------------- auto recovery
        check("reconnected on its own",
              await wait_for(lambda: device.connected, timeout=15), True)
        check("a second link was opened", len(created) >= 2, True)

        # -------------------------------------------------- commands resume
        await device.set_volume(33)
        await asyncio.sleep(0.3)
        check("commands flow again after recovery", len(created[-1].sent) > 0,
              True)

        # ------------------------------------------------------------ stop
        device.stop()
        check("unavailable after stop", device.connected, False)
        await asyncio.sleep(0.2)
        check("reader thread exits",
              bool(device._thread and device._thread.is_alive()), False)

        # sending after shutdown must be a no-op, not an exception
        try:
            await device.send(protocol.remocon_frame(*protocol.RC_POWER))
        except Exception as exc:  # noqa: BLE001
            failures.append(f"send after stop raised {exc!r}")
    finally:
        device_module.create_transport = original
        device.stop()


def main() -> int:
    asyncio.run(run())
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for failure in failures:
            print("  -", failure)
        return 1
    print("all power-off checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
