"""Find Ultimate devices with the ident service on UDP port 64.

A request is ``json`` followed by a token of at most 32 bytes; the device answers with a
JSON object that echoes the token in ``your_string``.
"""

from __future__ import annotations

import json
import secrets
import selectors
import socket
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .models import DiscoveredDevice

IDENT_PORT = 64
BROADCAST_ADDRESS = "255.255.255.255"
TOKEN_LIMIT = 32
_DATAGRAM_SIZE = 4096
_PROBE_ADDRESS = ("192.0.2.1", 9)

NO_REPLY_HINTS = (
    "the Ultimate Ident Service can be switched off (Network Settings, firmware 3.12 and later)",
    "firmware older than 3.11 has no ident service",
    "a broadcast does not cross routers, VLANs or guest WiFi isolation",
    "a local firewall may drop the UDP replies",
    "address a device directly with --target HOST, or register it with 'u2pctl devices add'",
)


@dataclass(frozen=True)
class Target:
    """Where an ident request is sent."""

    host: str
    port: int = IDENT_PORT

    @classmethod
    def parse(cls, text: str, default_port: int = IDENT_PORT) -> Target:
        host, sep, port = text.rpartition(":")
        if sep and port.isdigit() and host and not host.endswith(":"):
            return cls(host.strip("[]"), int(port))
        return cls(text.rstrip(":").strip("[]"), default_port)


@dataclass
class DiscoveryResult:
    """Devices that answered, and the replies that could not be used."""

    devices: list[DiscoveredDevice] = field(default_factory=list)
    malformed: list[str] = field(default_factory=list)
    duplicates: int = 0
    send_errors: list[str] = field(default_factory=list)


def local_ipv4_addresses() -> list[str]:
    """IPv4 addresses of this host that a broadcast can be sent from."""
    found: set[str] = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(_PROBE_ADDRESS)
            found.add(probe.getsockname()[0])
        except OSError:
            pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(str(info[4][0]))
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith("127.") and a != "0.0.0.0")


def parse_reply(data: bytes, address: str, port: int, token: str) -> DiscoveredDevice:
    """Decode one JSON ident reply. Raises ValueError for anything else."""
    reply = json.loads(data.decode("utf-8", errors="strict"))
    if not isinstance(reply, dict):
        raise ValueError("reply is not a JSON object")
    if reply.get("your_string") != token:
        raise ValueError("reply carries a different token")
    return DiscoveredDevice(
        address=address,
        port=port,
        product=str(reply.get("product", "")),
        firmware_version=str(reply.get("firmware_version", "")),
        fpga_version=str(reply.get("fpga_version", "")),
        core_version=str(reply.get("core_version", "")),
        hostname=str(reply.get("hostname", "")),
        menu_header=str(reply.get("menu_header", "")),
        unique_id=str(reply.get("unique_id", "")),
        password_protected=reply.get("password_protected") is True,
    )


def discover(
    targets: Sequence[Target] | None = None,
    *,
    timeout: float = 2.0,
    interfaces: Iterable[str] | None = None,
    port: int = IDENT_PORT,
) -> DiscoveryResult:
    """Send one ident request per target and collect replies until ``timeout`` passes.

    Without ``targets`` the request is broadcast from every address in ``interfaces``, or
    from every local IPv4 address when none is given.
    """
    token = secrets.token_hex(8)
    request = b"json" + token.encode()
    result = DiscoveryResult()
    sockets: list[socket.socket] = []
    try:
        if targets:
            sock = _open_socket(None)
            sockets.append(sock)
            for target in targets:
                _send(sock, request, target, result)
        else:
            sources: list[str | None] = list(interfaces or local_ipv4_addresses()) or [None]
            for source in sources:
                try:
                    sock = _open_socket(source)
                except OSError as exc:
                    result.send_errors.append(f"{source}: {exc}")
                    continue
                sockets.append(sock)
                _send(sock, request, Target(BROADCAST_ADDRESS, port), result)
        _collect(sockets, token, timeout, result)
    finally:
        for sock in sockets:
            sock.close()
    result.devices.sort(key=lambda d: (d.hostname, d.address, d.port))
    return result


def _open_socket(source: str | None) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind((source or "", 0))
    sock.setblocking(False)
    return sock


def _send(sock: socket.socket, request: bytes, target: Target, result: DiscoveryResult) -> None:
    try:
        sock.sendto(request, (target.host, target.port))
    except OSError as exc:
        result.send_errors.append(f"{target.host}:{target.port}: {exc}")


def _collect(
    sockets: list[socket.socket], token: str, timeout: float, result: DiscoveryResult
) -> None:
    seen: set[str] = set()
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector:
        for sock in sockets:
            selector.register(sock, selectors.EVENT_READ)
        while sockets and (remaining := deadline - time.monotonic()) > 0:
            for key, _ in selector.select(remaining):
                sock = key.fileobj  # type: ignore[assignment]
                try:
                    data, (address, port, *_rest) = sock.recvfrom(_DATAGRAM_SIZE)
                except OSError:
                    continue
                try:
                    device = parse_reply(data, address, port, token)
                except ValueError as exc:
                    result.malformed.append(f"{address}:{port}: {exc}")
                    continue
                if device.identity in seen:
                    result.duplicates += 1
                    continue
                seen.add(device.identity)
                result.devices.append(device)
