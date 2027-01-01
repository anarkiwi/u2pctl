"""Framing and error handling of the legacy command socket."""

from __future__ import annotations

import socket

import pytest

from u2pctl.exceptions import (
    AuthenticationError,
    ConfigurationError,
    DeviceTimeoutError,
    DeviceUnreachableError,
    ProtocolError,
)
from u2pctl.transports import tcp
from u2pctl.transports.tcp import LegacyTcpClient, encode_command


class FakeSocket:
    def __init__(self, incoming=(), send_error=None):
        self.sent = b""
        self.closed = False
        self._incoming = list(incoming)
        self._send_error = send_error

    def sendall(self, data):
        if self._send_error:
            raise self._send_error
        self.sent += data

    def recv(self, count):
        chunk = self._incoming.pop(0) if self._incoming else b""
        if isinstance(chunk, Exception):
            raise chunk
        assert len(chunk) <= count
        return chunk

    def close(self):
        self.closed = True


@pytest.fixture(name="connect")
def connect_fixture(monkeypatch):
    def install(sock):
        calls = []

        def create_connection(address, timeout=None):
            calls.append((address, timeout))
            if isinstance(sock, Exception):
                raise sock
            return sock

        monkeypatch.setattr(socket, "create_connection", create_connection)
        return calls

    return install


@pytest.mark.parametrize(
    ("command", "payload", "expected"),
    [
        (tcp.CMD_RESET, b"", "04ff0000"),
        (tcp.CMD_IDENTIFY, b"", "0eff0000"),
        (tcp.CMD_DMA, b"\x01\x08\x60", "01ff0300010860"),
        (tcp.CMD_KEYB, b"RUN\r", "03ff040052554e0d"),
        (tcp.CMD_AUTHENTICATE, b"pw", "1fff02007077"),
        (tcp.CMD_MOUNT_IMG, b"", "0aff000000"),
        (tcp.CMD_RUN_IMG, b"\xaa\x55", "0bff020000aa55"),
        (tcp.CMD_RUN_CRT, b"\x43", "0dff01000043"),
    ],
)
def test_encode_command(command, payload, expected):
    assert encode_command(command, payload) == bytes.fromhex(expected)


@pytest.mark.parametrize(
    ("command", "size", "header"),
    [
        (tcp.CMD_DMAWRITE, 0xFFFF, "06ffffff"),
        (tcp.CMD_DMARUN, 0x0102, "02ff0201"),
        (tcp.CMD_MOUNT_IMG, 0x010000, "0aff000001"),
        (tcp.CMD_RUN_IMG, 0x02AB00, "0bff00ab02"),
        (tcp.CMD_RUN_CRT, 0xFFFFFF, "0dffffffff"),
    ],
)
def test_encode_command_length_fields(command, size, header):
    frame = encode_command(command, bytes(size))
    assert frame[: len(header) // 2] == bytes.fromhex(header)
    assert len(frame) == len(header) // 2 + size


@pytest.mark.parametrize(
    ("command", "size", "bits"),
    [(tcp.CMD_DMA, 1 << 16, 16), (tcp.CMD_POWEROFF, 1 << 16, 16), (tcp.CMD_RUN_CRT, 1 << 24, 24)],
)
def test_encode_command_refuses_oversized_payloads(command, size, bits):
    with pytest.raises(ConfigurationError, match=f"{bits}-bit length field"):
        encode_command(command, bytes(size))


def test_wide_commands_are_exactly_the_image_commands():
    assert frozenset({0xFF0A, 0xFF0B, 0xFF0D}) == tcp.WIDE_LENGTH_COMMANDS


def test_identify_reads_a_length_prefixed_title(connect):
    sock = FakeSocket([b"\x05", b"He", b"llo"])
    calls = connect(sock)
    with LegacyTcpClient("device.test", port=6464, timeout=2.5) as client:
        assert client.identify() == "Hello"
    assert calls == [(("device.test", 6464), 2.5)]
    assert sock.sent == bytes.fromhex("0eff0000")
    assert sock.closed


def test_password_is_sent_first_and_must_be_accepted(connect):
    accepted = FakeSocket([b"\x01"])
    connect(accepted)
    with LegacyTcpClient("device.test", password="pw") as client:
        client.reset()
    assert accepted.sent == bytes.fromhex("1fff02007077" + "04ff0000")

    rejected = FakeSocket([b"\x00"])
    connect(rejected)
    with (
        pytest.raises(AuthenticationError, match="rejected the password"),
        LegacyTcpClient("device.test", password="bad"),
    ):
        pytest.fail("the session opened")
    assert rejected.closed


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (lambda c: c.reset(), "04ff0000"),
        (lambda c: c.poweroff(), "0cff0000"),
        (lambda c: c.load_prg(b"\x01\x08\x60"), "02ff0300010860"),
        (lambda c: c.load_prg(b"\x01\x08\x60", run=False), "01ff0300010860"),
        (lambda c: c.write_memory(0xD020, b"\x00\x01"), "06ff040020d00001"),
        (lambda c: c.write_memory(0xFFFF, b"\x07"), "06ff0300ffff07"),
        (lambda c: c.type_keys(b"LIST\r"), "03ff05004c4953540d"),
        (lambda c: c.mount_image(b"\x11\x22"), "0aff0200001122"),
        (lambda c: c.mount_image(b"\x11\x22", run=True), "0bff0200001122"),
        (lambda c: c.run_crt(b"C64"), "0dff030000433634"),
    ],
)
def test_commands_are_framed(connect, call, expected):
    sock = FakeSocket()
    connect(sock)
    with LegacyTcpClient("device.test") as client:
        call(client)
    assert sock.sent == bytes.fromhex(expected)


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.write_memory(0x10000, b"\x00"),
        lambda c: c.write_memory(-1, b"\x00"),
        lambda c: c.write_memory(0xFFFF, b"\x00\x01"),
        lambda c: c.type_keys(bytes(tcp.KEYBOARD_BUFFER_SIZE + 1)),
    ],
)
def test_invalid_commands_send_nothing(connect, call):
    sock = FakeSocket()
    connect(sock)
    with LegacyTcpClient("device.test") as client, pytest.raises(ConfigurationError):
        call(client)
    assert sock.sent == b""


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (TimeoutError(), DeviceTimeoutError),
        (ConnectionRefusedError(), DeviceUnreachableError),
        (OSError("no route"), DeviceUnreachableError),
    ],
)
def test_connection_and_send_failures(connect, failure, error):
    connect(failure)
    with pytest.raises(error) as caught, LegacyTcpClient("device.test"):
        pytest.fail("the session opened")
    assert caught.type is error

    connect(FakeSocket(send_error=failure))
    with LegacyTcpClient("device.test") as client, pytest.raises(error) as caught:
        client.reset()
    assert caught.type is error


@pytest.mark.parametrize(
    ("incoming", "error"),
    [
        ([b"\x05", b"He"], ProtocolError),
        ([], ProtocolError),
        ([TimeoutError()], DeviceTimeoutError),
    ],
)
def test_receive_failures(connect, incoming, error):
    connect(FakeSocket(incoming))
    with LegacyTcpClient("device.test") as client, pytest.raises(error):
        client.identify()


def test_commands_need_an_open_connection():
    client = LegacyTcpClient("device.test")
    with pytest.raises(ConfigurationError, match="not connected"):
        client.reset()
    client.close()
