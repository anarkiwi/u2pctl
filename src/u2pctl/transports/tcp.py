"""The legacy binary command socket on TCP port 64 ("Ultimate DMA Service").

A message is a little-endian 16-bit command, a 16-bit payload length and the payload. The
image commands carry a third length byte. Only commands found in the firmware's
``socket_dma.cc`` are offered here.
"""

from __future__ import annotations

import socket
import struct
from types import TracebackType

from ..exceptions import (
    AuthenticationError,
    ConfigurationError,
    DeviceTimeoutError,
    DeviceUnreachableError,
    ProtocolError,
)

CMD_DMA = 0xFF01
CMD_DMARUN = 0xFF02
CMD_KEYB = 0xFF03
CMD_RESET = 0xFF04
CMD_DMAWRITE = 0xFF06
CMD_MOUNT_IMG = 0xFF0A
CMD_RUN_IMG = 0xFF0B
CMD_POWEROFF = 0xFF0C
CMD_RUN_CRT = 0xFF0D
CMD_IDENTIFY = 0xFF0E
CMD_AUTHENTICATE = 0xFF1F

WIDE_LENGTH_COMMANDS = frozenset({CMD_MOUNT_IMG, CMD_RUN_IMG, CMD_RUN_CRT})
KEYBOARD_BUFFER_SIZE = 10


def encode_command(command: int, payload: bytes = b"") -> bytes:
    """Frame one command for the socket."""
    size = len(payload)
    if command in WIDE_LENGTH_COMMANDS:
        if size >= 1 << 24:
            raise ConfigurationError(f"payload of {size} bytes exceeds the 24-bit length field")
        return struct.pack("<HHB", command, size & 0xFFFF, size >> 16) + payload
    if size >= 1 << 16:
        raise ConfigurationError(f"payload of {size} bytes exceeds the 16-bit length field")
    return struct.pack("<HH", command, size) + payload


class LegacyTcpClient:
    """A connection to the command socket. Use as a context manager."""

    def __init__(
        self, host: str, *, port: int = 64, password: str | None = None, timeout: float = 5.0
    ) -> None:
        self.host = host
        self.port = port
        self._password = password
        self._timeout = timeout
        self._sock: socket.socket | None = None

    def __enter__(self) -> LegacyTcpClient:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self._timeout)
        except TimeoutError as exc:
            raise DeviceTimeoutError(f"{self.host}: command socket timed out") from exc
        except OSError as exc:
            raise DeviceUnreachableError(f"{self.host}: command socket: {exc}") from exc
        if self._password:
            self._send(CMD_AUTHENTICATE, self._password.encode())
            if self._receive(1) != b"\x01":
                self.close()
                raise AuthenticationError(f"{self.host}: command socket rejected the password")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def _send(self, command: int, payload: bytes = b"") -> None:
        if self._sock is None:
            raise ConfigurationError("command socket is not connected")
        try:
            self._sock.sendall(encode_command(command, payload))
        except TimeoutError as exc:
            raise DeviceTimeoutError(f"{self.host}: command socket timed out") from exc
        except OSError as exc:
            raise DeviceUnreachableError(f"{self.host}: command socket: {exc}") from exc

    def _receive(self, count: int) -> bytes:
        assert self._sock is not None
        data = b""
        try:
            while len(data) < count:
                chunk = self._sock.recv(count - len(data))
                if not chunk:
                    raise ProtocolError(f"{self.host}: command socket closed by the device")
                data += chunk
        except TimeoutError as exc:
            raise DeviceTimeoutError(f"{self.host}: no answer on the command socket") from exc
        except OSError as exc:
            raise DeviceUnreachableError(f"{self.host}: command socket: {exc}") from exc
        return data

    def identify(self) -> str:
        """The menu title line, for example ``*** Ultimate II+ 3.14d (11F) ***``."""
        self._send(CMD_IDENTIFY)
        (length,) = self._receive(1)
        return self._receive(length).decode("latin-1")

    def reset(self) -> None:
        """Reset the C64."""
        self._send(CMD_RESET)

    def poweroff(self) -> None:
        """Power the machine off (Ultimate 64 only; cartridges ignore it)."""
        self._send(CMD_POWEROFF)

    def load_prg(self, program: bytes, *, run: bool = True) -> None:
        """Load a PRG, load address included, into C64 memory and optionally run it."""
        self._send(CMD_DMARUN if run else CMD_DMA, program)

    def write_memory(self, address: int, data: bytes) -> None:
        if not 0 <= address <= 0xFFFF or address + len(data) > 0x10000:
            raise ConfigurationError("memory write outside $0000-$FFFF")
        self._send(CMD_DMAWRITE, struct.pack("<H", address) + data)

    def type_keys(self, petscii: bytes) -> None:
        """Put bytes into the C64 keyboard buffer."""
        if len(petscii) > KEYBOARD_BUFFER_SIZE:
            raise ConfigurationError(f"the keyboard buffer holds {KEYBOARD_BUFFER_SIZE} keys")
        self._send(CMD_KEYB, petscii)

    def mount_image(self, image: bytes, *, run: bool = False) -> None:
        """Mount a D64 image on drive A, and with ``run`` also load and run its first file."""
        self._send(CMD_RUN_IMG if run else CMD_MOUNT_IMG, image)

    def run_crt(self, cartridge: bytes) -> None:
        self._send(CMD_RUN_CRT, cartridge)
