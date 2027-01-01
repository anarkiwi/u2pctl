"""Fixtures shared by the integration suites: simulators, clients and the real CLI."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import tomli_w

from u2pctl.client import UltimateClient
from u2pctl.fleet import DeviceEntry
from u2pctl.simulator import DeviceSpec, SimulatedDevice, build_image

CLI_TIMEOUT = 120
UNROUTED_URL = "http://127.0.0.1:1/no-release-server"


@pytest.fixture
def make_sim() -> Iterator[Callable[..., SimulatedDevice]]:
    """Start simulated devices from ``DeviceSpec`` keywords; all are stopped at teardown."""
    running: list[SimulatedDevice] = []

    def factory(**spec: Any) -> SimulatedDevice:
        device = SimulatedDevice(DeviceSpec(**spec)).start()
        running.append(device)
        return device

    yield factory
    for device in reversed(running):
        device.stop()


@pytest.fixture
def sim(make_sim: Callable[..., SimulatedDevice]) -> SimulatedDevice:
    return make_sim()


@pytest.fixture
def client_for() -> Iterator[Callable[..., UltimateClient]]:
    """Build a client for a simulator; it does not retry unless asked to."""
    opened: list[UltimateClient] = []

    def factory(device: SimulatedDevice, **kwargs: Any) -> UltimateClient:
        ports = device.ports
        options: dict[str, Any] = {
            "password": device.spec.password or None,
            "http_port": ports["http_port"],
            "ftp_port": ports["ftp_port"],
            "tcp_port": ports["tcp_port"],
            "timeout": 5.0,
            "retries": 0,
            **kwargs,
        }
        client = UltimateClient(device.host, **options)
        opened.append(client)
        return client

    yield factory
    for client in opened:
        client.close()


@pytest.fixture
def client(sim: SimulatedDevice, client_for: Callable[..., UltimateClient]) -> UltimateClient:
    return client_for(sim)


@pytest.fixture
def entry_for() -> Callable[..., DeviceEntry]:
    """The fleet entry of a simulator, named after its spec."""

    def build(device: SimulatedDevice, **overrides: Any) -> DeviceEntry:
        return DeviceEntry(**{"name": device.spec.name, **device.fleet_entry(), **overrides})

    return build


@pytest.fixture
def fleet_config(tmp_path: Path) -> Callable[..., Path]:
    """Write the u2pctl configuration the CLI fixture reads, one table per simulator.

    ``password_env`` maps a device name to the environment variable that replaces its
    stored password; ``overrides`` maps a device name to extra or replaced keys.
    """

    def write(
        *devices: SimulatedDevice,
        password_env: Mapping[str, str] | None = None,
        overrides: Mapping[str, Mapping[str, Any]] | None = None,
        defaults: Mapping[str, Any] | None = None,
        path: Path | None = None,
    ) -> Path:
        tables: dict[str, dict[str, Any]] = {}
        for device in devices:
            table = device.fleet_entry()
            if variable := (password_env or {}).get(device.spec.name):
                table.pop("password", None)
                table["password_env"] = variable
            table.update((overrides or {}).get(device.spec.name, {}))
            tables[device.spec.name] = table
        target = path or tmp_path / "u2pctl.toml"
        document = {"defaults": {"timeout": 5.0, **(defaults or {})}, "devices": tables}
        target.write_text(tomli_w.dumps(document), encoding="utf-8")
        return target

    return write


@dataclass
class CliResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    def json(self) -> Any:
        """The whole of stdout as one JSON document; anything else on stdout fails."""
        return json.loads(self.stdout)

    def __str__(self) -> str:
        return (
            f"u2pctl {' '.join(self.args)} -> {self.returncode}\n"
            f"--- stdout ---\n{self.stdout}--- stderr ---\n{self.stderr}"
        )


def cli_environment(tmp_path: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of a CLI subprocess: local state in ``tmp_path``, no network defaults."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("U2PCTL_") and k not in ("NO_COLOR", "FORCE_COLOR")
    }
    env.update(
        U2PCTL_CONFIG=str(tmp_path / "u2pctl.toml"),
        U2PCTL_STATE_DIR=str(tmp_path / "state"),
        U2PCTL_CACHE_DIR=str(tmp_path / "cache"),
        U2PCTL_RELEASES_URL=UNROUTED_URL,
        COLUMNS="200",
        TERM="dumb",
    )
    env.update(extra or {})
    return env


@pytest.fixture
def cli_env(tmp_path: Path) -> Callable[..., dict[str, str]]:
    return lambda extra=None: cli_environment(tmp_path, extra)


@pytest.fixture
def run_cli(tmp_path: Path) -> Callable[..., CliResult]:
    """Run ``python -m u2pctl`` as a subprocess, in ``tmp_path`` and without a terminal.

    ``check`` asserts the exit code. A Python traceback on stderr always fails the test.
    """

    def run(
        *args: str | os.PathLike[str],
        env: Mapping[str, str] | None = None,
        check: int | None = None,
    ) -> CliResult:
        words = tuple(str(a) for a in args)
        done = subprocess.run(
            [sys.executable, "-m", "u2pctl", *words],
            env=cli_environment(tmp_path, env),
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT,
            check=False,
        )
        result = CliResult(words, done.returncode, done.stdout, done.stderr)
        assert "Traceback (most recent call last)" not in done.stderr, str(result)
        if check is not None:
            assert result.returncode == check, str(result)
        return result

    return run


def release_archive(version: str, members: Mapping[str, bytes] | None = None) -> bytes:
    """A release zip holding a synthetic ``update_v<version>.u2p`` and a readme."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(f"update_v{version}.u2p", build_image(version))
        bundle.writestr("README.txt", f"synthetic release {version}\n")
        for name, data in (members or {}).items():
            bundle.writestr(name, data)
    return buffer.getvalue()


def blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


@dataclass
class ReleaseSite:
    """A loopback stand-in for the upstream release listing and its archives."""

    archives: dict[str, bytes]
    listing_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: list[str] = field(default_factory=list)
    _server: ThreadingHTTPServer | None = None
    _thread: threading.Thread | None = None

    @property
    def base(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def url(self) -> str:
        return f"{self.base}/contents/"

    @staticmethod
    def archive(version: str, members: Mapping[str, bytes] | None = None) -> bytes:
        return release_archive(version, members)

    def listing(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = [{"name": "factory", "type": "dir", "size": 0}]
        for name, data in sorted(self.archives.items()):
            entry = {
                "name": name,
                "type": "file",
                "size": len(data),
                "sha": blob_sha1(data),
                "download_url": f"{self.base}/raw/{name}",
            }
            entries.append({**entry, **self.listing_overrides.get(name, {})})
        return entries

    def start(self) -> ReleaseSite:
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                site.requests.append(self.path)
                name = self.path.removeprefix("/raw/")
                if self.path == "/contents/":
                    body, kind = json.dumps(site.listing()).encode(), "application/json"
                elif self.path.startswith("/raw/") and name in site.archives:
                    body, kind = site.archives[name], "application/zip"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, args=(0.05,), daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None and self._thread is not None:
            self._server.shutdown()
            self._thread.join(timeout=5)
            self._server.server_close()
            self._server = self._thread = None


@pytest.fixture
def release_site() -> Iterator[ReleaseSite]:
    """Serves ``ultimate_3.15.zip`` and ``ultimate_3.16.zip``; tests may add archives."""
    site = ReleaseSite(
        {f"ultimate_{version}.zip": release_archive(version) for version in ("3.15", "3.16")}
    ).start()
    yield site
    site.stop()


@pytest.fixture
def image_file(tmp_path: Path) -> Callable[..., Path]:
    """Write a synthetic update image named ``update_v<version>.<extension>``."""

    def write(version: str = "3.16", extension: str = "u2p", family: str | None = None) -> Path:
        path = tmp_path / "images" / f"update_v{version}.{extension}"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(build_image(version, family=family))
        return path

    return write
