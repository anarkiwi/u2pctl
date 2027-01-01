"""A running simulated device: state plus its network services on loopback ports."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from .control import ControlServer, SimControl
from .ftp import FtpServer
from .servers import CommandServer, HttpServer, IdentServer
from .state import DeviceState


@dataclass(frozen=True)
class DeviceSpec:
    """How to build one simulated device. Port 0 asks the system for a free port."""

    name: str = "sim"
    model: str = "u2p"
    firmware: str = "3.14d"
    unique_id: str = "A1B2C3"
    hostname: str | None = None
    password: str = ""
    storage_limit: int | None = None
    http_port: int = 0
    ftp_port: int = 0
    discovery_port: int = 0
    tcp_port: int = 0
    control_port: int = 0


class SimulatedDevice:
    """Start with ``start()`` or use as a context manager."""

    def __init__(
        self, spec: DeviceSpec | None = None, *, host: str = "127.0.0.1", root: Path | None = None
    ) -> None:
        self.spec = spec or DeviceSpec()
        self.host = host
        self._tempdir: tempfile.TemporaryDirectory[str] | None = None
        if root is None:
            self._tempdir = tempfile.TemporaryDirectory(  # pylint: disable=consider-using-with
                prefix="u2pctl-sim-"
            )
            root = Path(self._tempdir.name)
        self.state = DeviceState(
            root,
            model=self.spec.model,
            firmware=self.spec.firmware,
            hostname=self.spec.hostname,
            unique_id=self.spec.unique_id,
            password=self.spec.password,
            storage_limit=self.spec.storage_limit,
        )
        spec, state = self.spec, self.state
        self.http = HttpServer(state, host, spec.http_port)
        self.ftp = FtpServer(state, host, spec.ftp_port)
        self.ident = IdentServer(state, host, spec.discovery_port)
        self.command = CommandServer(state, host, spec.tcp_port)
        self.control_server = ControlServer(state, host, spec.control_port)
        self.control = SimControl(self.control_server.port, host)
        self._servers = (self.http, self.ftp, self.ident, self.command, self.control_server)

    def start(self) -> SimulatedDevice:
        for server in self._servers:
            server.start()
        return self

    def stop(self) -> None:
        for server in self._servers:
            server.stop()
        if self._tempdir is not None:
            self._tempdir.cleanup()

    def __enter__(self) -> SimulatedDevice:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    @property
    def ports(self) -> dict[str, int]:
        return {
            "http_port": self.http.port,
            "ftp_port": self.ftp.port,
            "discovery_port": self.ident.port,
            "tcp_port": self.command.port,
            "control_port": self.control_server.port,
        }

    def fleet_entry(self) -> dict[str, Any]:
        """A ``[devices.<name>]`` table for the u2pctl configuration file."""
        entry: dict[str, Any] = {"host": self.host, **self.ports}
        if self.spec.password:
            entry["password"] = self.spec.password
        return entry


DEMO_FLEET = (
    DeviceSpec(name="workshop", firmware="3.16", unique_id="C0FFEE"),
    DeviceSpec(name="c64c", firmware="3.16", unique_id="BEEF01"),
    DeviceSpec(name="breadbin", firmware="3.14d", unique_id="FACADE"),
)
