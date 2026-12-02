"""RFCOMM (Bluetooth SPP) transport for the MAX Juke integration.

Two implementations are tried in order:

1. CPython's own AF_BLUETOOTH support, when the interpreter was built with the
   bluetooth headers (``HAVE_BLUETOOTH_BLUETOOTH_H``).
2. A raw libc fallback via ctypes, which works on any Linux regardless of how
   the Python interpreter was compiled.  The second path is the one that runs
   in practice, because most Python images are built without the bluetooth
   headers.

Linux only: Windows and macOS have no ``AF_BLUETOOTH``, so every connection
attempt there fails with ``cannot_connect``.

Linux constants:
    AF_BLUETOOTH = 31, SOCK_STREAM = 1, BTPROTO_RFCOMM = 3
    struct sockaddr_rc { uint16 family; uint8 bdaddr[6]; uint8 channel; }
    -> 10 bytes on the wire (alignment padding after the channel byte).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import logging
import os
import select
import socket
import struct
import threading
import time
from collections.abc import Callable

LOG = logging.getLogger(__name__)

AF_BLUETOOTH = 31
SOCK_STREAM = 1
BTPROTO_RFCOMM = 3

# Which RFCOMM channel the speaker listens on.  The application asks SDP for
# it, we brute-force scan instead; channel 0 means "auto detect".
DEFAULT_CHANNEL_ORDER = (1, 4, 3, 5, 6, 2, 7, 8, 9, 10, 11, 12, 16, 20, 25, 30)

# A silent channel costs one connect_timeout; this caps the whole scan so a
# powered-off speaker cannot occupy a worker for minutes.
TOTAL_CONNECT_BUDGET = 30.0

# How long a single synchronous write may take before we give up.
SEND_TIMEOUT = 5.0


class TransportError(Exception):
    """Raised when the RFCOMM link cannot be established or is broken."""


class _Aborted(TransportError):
    """The caller asked us to stop scanning."""


# Public name for the same exception: the reader logs a cancelled scan at debug
# level instead of warning about it on every shutdown.
Aborted = _Aborted


class _BaseTransport:
    """Channel scan shared by both implementations."""

    name = "base"

    def __init__(self, address: str, channel: int, connect_timeout: float,
                 should_stop: Callable[[], bool] | None,
                 deadline: float) -> None:
        self._address = address
        self._channel = channel
        # The channel that actually accepted, filled in by connect().
        self.channel = channel
        self._connect_timeout = connect_timeout
        self._should_stop = should_stop
        self._deadline = deadline
        # One line per failed channel attempt, so the final error explains
        # "refused" vs "timed out" instead of only showing the last channel.
        self._causes: list[str] = []

    def _cause(self, channel: int, reason: str) -> None:
        line = f"ch{channel}: {reason}"
        if line not in self._causes:
            self._causes.append(line)

    def _failure(self) -> TransportError:
        seen = list(dict.fromkeys(self._causes))[:6]
        detail = "; ".join(seen) if seen else "no channel attempted"
        return TransportError(
            f"no RFCOMM channel accepted {self._address}: {detail}")

    def _channels(self):
        """Yield the channels to try, honouring the stop signal and the budget."""
        order = (self._channel,) if self._channel else DEFAULT_CHANNEL_ORDER
        for channel in order:
            if self._should_stop is not None and self._should_stop():
                raise _Aborted("connect scan cancelled")
            if time.monotonic() > self._deadline:
                raise _Aborted("connect scan ran out of budget")
            yield channel

    @staticmethod
    def _parse_address(address: str) -> list[int]:
        try:
            octets = [int(part, 16) for part in address.split(":")]
        except ValueError as exc:
            raise TransportError(f"invalid bluetooth address {address!r}") from exc
        if len(octets) != 6 or any(octet > 0xFF for octet in octets):
            raise TransportError(f"invalid bluetooth address {address!r}")
        return octets


class _StdlibTransport(_BaseTransport):
    """RFCOMM client built on CPython's own AF_BLUETOOTH support."""

    name = "stdlib"

    def __init__(self, address: str, channel: int, connect_timeout: float,
                 should_stop: Callable[[], bool] | None = None,
                 deadline: float | None = None) -> None:
        super().__init__(address, channel, connect_timeout, should_stop,
                         deadline if deadline is not None
                         else time.monotonic() + TOTAL_CONNECT_BUDGET)
        self._sock: socket.socket | None = None

    def connect(self) -> None:
        # Validate first so a typo cannot leave half-open resources behind.
        self._parse_address(self._address)
        for channel in self._channels():
            sock = socket.socket(AF_BLUETOOTH, SOCK_STREAM, BTPROTO_RFCOMM)
            sock.settimeout(self._connect_timeout)
            try:
                sock.connect((self._address, channel))
            except OSError as exc:
                sock.close()
                self._cause(channel, exc.strerror or str(exc))
                LOG.debug("channel %s refused: %s", channel, exc)
                continue
            sock.settimeout(None)
            sock.setblocking(False)
            self._sock = sock
            self.channel = channel
            LOG.info("RFCOMM connected on channel %s", channel)
            return
        raise self._failure()

    def send(self, data: bytes) -> None:
        sock = self._sock
        if sock is None:
            raise TransportError("not connected")
        try:
            sock.setblocking(True)
            sock.settimeout(SEND_TIMEOUT)
            sock.sendall(data)
        except OSError as exc:
            raise TransportError(str(exc)) from exc
        finally:
            # Re-read into a local: close() may have cleared self._sock and
            # touching it again here would raise inside the finally.
            if sock is not None:
                try:
                    sock.setblocking(False)
                except OSError:
                    pass

    def recv(self, size: int, timeout: float) -> bytes:
        sock = self._sock
        if sock is None:
            raise TransportError("not connected")
        deadline = time.monotonic() + timeout
        chunks: list[bytes] = []
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                ready, _, _ = select.select([sock], [], [], remaining)
                if not ready:
                    break
                chunk = sock.recv(size)
                if not chunk:
                    raise TransportError("remote closed the link")
                chunks.append(chunk)
                # Sockets hand over whatever is queued, so a short chunk just
                # means nothing more is ready right now.
                if len(chunk) < size:
                    break
        except BlockingIOError:
            pass
        except OSError as exc:
            raise TransportError(str(exc)) from exc
        return b"".join(chunks)

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


class _LibcTransport(_BaseTransport):
    """RFCOMM client through raw libc, independent of the Python build."""

    name = "libc"

    def __init__(self, address: str, channel: int, connect_timeout: float,
                 should_stop: Callable[[], bool] | None = None,
                 deadline: float | None = None) -> None:
        super().__init__(address, channel, connect_timeout, should_stop,
                         deadline if deadline is not None
                         else time.monotonic() + TOTAL_CONNECT_BUDGET)
        self._fd: int | None = None
        # close() may run from another thread while this one is in select():
        # serialise the swap so we never close the same descriptor twice.
        self._fd_lock = threading.Lock()

    @staticmethod
    def _libc():
        name = ctypes.util.find_library("c") or None
        lib = ctypes.CDLL(name, use_errno=True)
        lib.socket.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.socket.restype = ctypes.c_int
        lib.connect.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
        lib.connect.restype = ctypes.c_int
        lib.close.argtypes = [ctypes.c_int]
        lib.close.restype = ctypes.c_int
        lib.fcntl.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.fcntl.restype = ctypes.c_int
        return lib

    def _sockaddr_rc(self, address: str, channel: int) -> ctypes.Array:
        octets = self._parse_address(address)
        # bluetoothd stores bdaddr least-significant-octet first.
        raw = bytes(reversed(octets))
        blob = struct.pack("<H", AF_BLUETOOTH) + raw + bytes([channel & 0xFF])
        blob = blob.ljust(10, b"\x00")
        return ctypes.create_string_buffer(blob, len(blob))

    def connect(self) -> None:
        # Parse once, before any descriptor exists: a bad address must not
        # leak one fd per channel attempt.
        self._sockaddr_rc(self._address, 0)
        lib = self._libc()
        for channel in self._channels():
            fd = lib.socket(AF_BLUETOOTH, SOCK_STREAM, BTPROTO_RFCOMM)
            if fd < 0:
                err = ctypes.get_errno()
                raise TransportError(f"socket(AF_BLUETOOTH): {os.strerror(err)}")
            opened_ok = False
            try:
                addr = self._sockaddr_rc(self._address, channel)
                self._set_blocking(lib, fd, False)
                rc = lib.connect(fd, ctypes.byref(addr), len(addr.raw))
                if rc != 0:
                    err = ctypes.get_errno()
                    # Non-blocking connect reports EINPROGRESS; poll for writability.
                    if err in (errno.EINPROGRESS, errno.EALREADY,
                               errno.EAGAIN, errno.EWOULDBLOCK):
                        rc = self._wait_connect(lib, fd)
                if rc != 0:
                    err = ctypes.get_errno()
                    self._cause(channel, os.strerror(err))
                    LOG.debug("channel %s refused: %s", channel,
                              os.strerror(err))
                    continue
                opened_ok = True
            finally:
                if not opened_ok:
                    try:
                        lib.close(fd)
                    except Exception:  # noqa: BLE001
                        pass
            self._set_blocking(lib, fd, False)
            with self._fd_lock:
                self._fd = fd
            self.channel = channel
            LOG.info("RFCOMM connected on channel %s (libc)", channel)
            return
        raise self._failure()

    def _wait_connect(self, lib, fd: int) -> int:
        deadline = time.monotonic() + self._connect_timeout
        while time.monotonic() < deadline:
            try:
                _, writable, _ = select.select([], [fd], [], 0.2)
            except OSError as exc:          # fd closed underneath us
                ctypes.set_errno(exc.errno or errno.EBADF)
                return -1
            if not writable:
                continue
            err = ctypes.c_int(0)
            size = ctypes.c_uint(ctypes.sizeof(err))
            # getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &len)
            getsockopt = lib.getsockopt
            getsockopt.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_void_p, ctypes.c_void_p,
            ]
            getsockopt.restype = ctypes.c_int
            if getsockopt(fd, 1, 4, ctypes.byref(err), ctypes.byref(size)) != 0:
                return -1
            if err.value == 0:
                return 0
            ctypes.set_errno(err.value)
            return -1
        ctypes.set_errno(errno.ETIMEDOUT)
        return -1

    @staticmethod
    def _set_blocking(lib, fd: int, blocking: bool) -> None:
        F_GETFL = 3
        F_SETFL = 4
        O_NONBLOCK = 0x800
        flags = lib.fcntl(fd, F_GETFL, 0)
        if flags < 0:
            return
        if blocking:
            flags &= ~O_NONBLOCK
        else:
            flags |= O_NONBLOCK
        lib.fcntl(fd, F_SETFL, flags)

    def send(self, data: bytes) -> None:
        fd = self._fd
        if fd is None:
            raise TransportError("not connected")
        total = 0
        deadline = time.monotonic() + SEND_TIMEOUT
        while total < len(data):
            try:
                written = os.write(fd, data[total:])
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TransportError("write timeout") from None
                try:
                    select.select([], [fd], [], 0.1)
                except OSError as exc:      # fd closed underneath us
                    raise TransportError(str(exc)) from exc
                continue
            except OSError as exc:
                raise TransportError(str(exc)) from exc
            if written <= 0:
                raise TransportError("short write")
            total += written

    def recv(self, size: int, timeout: float) -> bytes:
        fd = self._fd
        if fd is None:
            raise TransportError("not connected")
        deadline = time.monotonic() + timeout
        chunks: list[bytes] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                ready, _, _ = select.select([fd], [], [], remaining)
            except OSError as exc:
                # EBADF when another thread closed the descriptor; treat it as
                # a lost link rather than letting the reader thread die.
                raise TransportError(str(exc)) from exc
            if not ready:
                break
            try:
                chunk = os.read(fd, size)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise TransportError(str(exc)) from exc
            if not chunk:
                raise TransportError("remote closed the link")
            chunks.append(chunk)
            # Short read just means nothing more is queued right now.
            if len(chunk) < size:
                break
        return b"".join(chunks)

    def close(self) -> None:
        with self._fd_lock:
            fd, self._fd = self._fd, None
        if fd is not None:
            try:
                self._libc().close(fd)
            except Exception:  # noqa: BLE001 - best effort teardown
                pass


def create_transport(address: str, channel: int = 0,
                     connect_timeout: float = 2.0,
                     should_stop: Callable[[], bool] | None = None,
                     total_budget: float = TOTAL_CONNECT_BUDGET):
    """Return the first RFCOMM client this interpreter can actually construct.

    ``should_stop`` is polled before every channel attempt so a shutdown can
    abandon a scan, and ``total_budget`` caps the whole scan regardless.
    """
    candidates: list[type[_BaseTransport]] = []
    if hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM"):
        candidates.append(_StdlibTransport)
    candidates.append(_LibcTransport)

    deadline = time.monotonic() + total_budget
    errors: list[str] = []
    for cls in candidates:
        try:
            transport = cls(address, channel, connect_timeout,
                            should_stop, deadline)
        except Exception as exc:  # noqa: BLE001 - construction is cheap and safe
            errors.append(f"{cls.name}: {exc}")
            continue
        try:
            transport.connect()
            LOG.info("using %s transport", cls.name)
            return transport
        except TransportError as exc:
            if isinstance(exc, _Aborted):
                raise
            errors.append(f"{cls.name}: {exc}")
            LOG.debug("%s transport failed: %s", cls.name, exc)
        except Exception as exc:  # noqa: BLE001 - fall through to the next one
            errors.append(f"{cls.name}: {exc}")
            LOG.debug("%s transport failed: %s", cls.name, exc)
    raise TransportError("all RFCOMM transports failed: " + " | ".join(errors))
