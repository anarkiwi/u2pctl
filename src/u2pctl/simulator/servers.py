"""Socket front ends of a simulated device: HTTP, UDP ident and the TCP command socket."""

from __future__ import annotations

import contextlib
import json
import socket
import socketserver
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

from . import rest
from .state import U64_MODELS, DeviceState, version_tuple

HANG_SECONDS = 30.0
REASONS = {203: "No Content"}


def abort(sock: socket.socket) -> None:
    """Close a connection the way a device that lost power would: without a goodbye."""
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    sock.close()


class _Server:
    """A listening socket served from a daemon thread."""

    server: socketserver.BaseServer
    thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.thread is not None:
            self.server.shutdown()
            self.thread.join(timeout=5)
            self.thread = None
        self.server.server_close()

    @property
    def port(self) -> int:
        address: Any = self.server.server_address
        return int(address[1])


class HttpServer(_Server):
    def __init__(self, state: DeviceState, host: str, port: int) -> None:
        stopping = threading.Event()
        self._stopping = stopping

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _serve(self) -> None:
                self.close_connection = True
                if not state.powered or not state.has_rest:
                    abort(self.connection)
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length) if length else b""
                response = rest.handle(state, self.command, self.path, dict(self.headers), body)
                if response.hang:
                    stopping.wait(HANG_SECONDS)
                    abort(self.connection)
                    return
                self.send_response_only(response.status, REASONS.get(response.status))
                self.send_header("Connection", "close")
                if response.content_type:
                    self.send_header("Content-Type", response.content_type)
                    self.send_header("Content-Length", str(len(response.body)))
                for key, value in response.headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(response.body)

            do_GET = do_PUT = do_POST = do_DELETE = _serve

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: Any, client_address: Any) -> None:
                pass

        self.server = Server((host, port), Handler)

    def stop(self) -> None:
        self._stopping.set()
        super().stop()


class IdentServer(_Server):
    """The UDP ident service: JSON for ``json<token>``, a comma separated line otherwise."""

    def __init__(self, state: DeviceState, host: str, port: int) -> None:
        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                data, sock = self.request
                with state.lock:
                    if (
                        not state.powered
                        or version_tuple(state.firmware) < (3, 11)
                        or state.current["Network Settings"].get("Ultimate Ident Service")
                        == "Disabled"
                        or state.take_fault("udp_silent")
                    ):
                        return
                    reply = ident_reply(state, data)
                    if state.take_fault("udp_truncated"):
                        reply = reply[: len(reply) // 2]
                sock.sendto(reply, self.client_address)

        self.server = socketserver.ThreadingUDPServer((host, port), Handler)
        self.server.daemon_threads = True


def ident_reply(state: DeviceState, request: bytes) -> bytes:
    if request[:4] != b"json":
        token = request[:32].decode("latin-1")
        return f"{token},{state.hostname},{state.menu_header()}".encode("latin-1")
    reply: dict[str, Any] = {
        "product": state.menu_header().strip("* "),
        "firmware_version": state.firmware,
        "fpga_version": state.fpga_version,
    }
    if state.model in U64_MODELS:
        reply["core_version"] = state.core_version
    reply["hostname"] = state.hostname
    reply["menu_header"] = state.menu_header()
    reply["your_string"] = request[4:36].decode("latin-1")
    if state.password:
        reply["password_protected"] = True
    if state.unique_id:
        reply["unique_id"] = state.unique_id
    return json.dumps(reply, indent=2).encode()


class CommandServer(_Server):
    """The legacy command socket: 16-bit command, 16-bit length (24-bit for images), payload."""

    WIDE = (0xFF0A, 0xFF0B, 0xFF0D)
    NAMES: ClassVar[dict[int, str]] = {
        0xFF01: "dma_load",
        0xFF02: "dma_run",
        0xFF03: "keyboard",
        0xFF04: "machine_reset",
        0xFF06: "dma_write",
        0xFF0A: "mount_image",
        0xFF0B: "run_image",
        0xFF0C: "poweroff",
        0xFF0D: "run_crt",
    }

    def __init__(self, state: DeviceState, host: str, port: int) -> None:
        wide, names = self.WIDE, self.NAMES

        class Handler(socketserver.StreamRequestHandler):
            def _read(self, count: int) -> bytes | None:
                data = self.rfile.read(count)
                return data if len(data) == count else None

            def handle(self) -> None:
                if (
                    not state.powered
                    or state.current["Network Settings"].get("Ultimate DMA Service") == "Disabled"
                ):
                    abort(self.connection)
                    return
                authenticated = not state.password
                while (header := self._read(2)) is not None:
                    (command,) = struct.unpack("<H", header)
                    if command & 0xFF00 != 0xFF00:
                        continue
                    if not authenticated and command != 0xFF1F:
                        return
                    if (size_bytes := self._read(2)) is None:
                        return
                    (size,) = struct.unpack("<H", size_bytes)
                    if command in wide:
                        if (high := self._read(1)) is None:
                            return
                        size |= high[0] << 16
                    payload = self._read(size) if size else b""
                    if payload is None:
                        return
                    if command == 0xFF1F:
                        authenticated = authenticated or payload.decode("latin-1") == state.password
                        self.wfile.write(b"\x01" if authenticated else b"\x00")
                        if not authenticated:
                            return
                    elif command == 0xFF0E:
                        title = state.menu_header().encode("latin-1")
                        self.wfile.write(bytes([len(title)]) + title)
                    elif command in names:
                        with state.lock:
                            state.record(names[command], size=size, via="tcp")

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = Server((host, port), Handler)
