"""Saved devices, target selection and running one operation across several devices."""

from __future__ import annotations

import os
import threading
import tomllib
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, TypeVar

import platformdirs
import tomli_w

from .backup import atomic_write
from .client import UltimateClient
from .exceptions import ConfigurationError, UltimateError

APP_NAME = "u2pctl"
CONFIG_ENV = "U2PCTL_CONFIG"
T = TypeVar("T")


def default_config_path() -> Path:
    if override := os.environ.get(CONFIG_ENV):
        return Path(override)
    return Path(platformdirs.user_config_dir(APP_NAME)) / "config.toml"


@dataclass(frozen=True)
class DeviceEntry:
    """One device: a saved ``[devices.<name>]`` table, or an ad-hoc ``--host``."""

    name: str
    host: str
    password_env: str = ""
    password: str = field(default="", repr=False)
    unique_id: str = ""
    http_port: int = 80
    ftp_port: int = 21
    tcp_port: int = 64
    discovery_port: int = 64
    control_port: int = 0

    def resolve_password(self) -> str | None:
        if self.password_env:
            value = os.getenv(f"{self.password_env}")
            if value is None:
                raise ConfigurationError(
                    f"device {self.name}: environment variable {self.password_env} is not set"
                )
            return value
        return self.password or os.environ.get("U2PCTL_PASSWORD") or None

    def client(self, timeout: float, **kwargs: Any) -> UltimateClient:
        return UltimateClient(
            self.host,
            password=self.resolve_password(),
            http_port=self.http_port,
            ftp_port=self.ftp_port,
            tcp_port=self.tcp_port,
            timeout=timeout,
            **kwargs,
        )

    def to_toml(self) -> dict[str, Any]:
        defaults = {f.name: f.default for f in fields(self)}
        return {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if f.name != "name" and getattr(self, f.name) != defaults[f.name]
        }


@dataclass
class FleetConfig:
    path: Path
    devices: dict[str, DeviceEntry] = field(default_factory=dict)
    timeout: float = 5.0
    concurrency: int = 3
    default_device: str = ""
    stage_dir: str = "/Usb0/firmware"

    @classmethod
    def load(cls, path: Path | None = None) -> FleetConfig:
        path = path or default_config_path()
        if not path.exists():
            return cls(path=path)
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigurationError(f"cannot read {path}: {exc}") from exc
        try:
            defaults = data.get("defaults", {})
            config = cls(
                path=path,
                timeout=float(defaults.get("timeout", 5.0)),
                concurrency=max(1, int(defaults.get("concurrency", 3))),
                default_device=str(defaults.get("device", "")),
                stage_dir=str(defaults.get("stage_dir", "/Usb0/firmware")),
            )
            known = {f.name: f.type for f in fields(DeviceEntry) if f.name != "name"}
            for name, table in data.get("devices", {}).items():
                unknown = set(table) - set(known)
                if unknown or "host" not in table:
                    problem = f"unknown keys {sorted(unknown)}" if unknown else "no host"
                    raise ConfigurationError(f"{path}: device {name}: {problem}")
                wrong = [k for k, v in table.items() if type(v).__name__ != known[k]]
                if wrong:
                    raise ConfigurationError(f"{path}: device {name}: wrong type for {wrong}")
                config.devices[name] = DeviceEntry(name=name, **table)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ConfigurationError(f"{path}: {exc}") from exc
        return config

    def save(self) -> None:
        defaults: dict[str, Any] = {"timeout": self.timeout, "concurrency": self.concurrency}
        if self.default_device:
            defaults["device"] = self.default_device
        if self.stage_dir != "/Usb0/firmware":
            defaults["stage_dir"] = self.stage_dir
        document = {
            "defaults": defaults,
            "devices": {name: self.devices[name].to_toml() for name in sorted(self.devices)},
        }
        atomic_write(self.path, tomli_w.dumps(document))

    def find(self, reference: str) -> DeviceEntry:
        """Look a device up by alias, unique id, or host."""
        if reference in self.devices:
            return self.devices[reference]
        matches = [
            d
            for d in self.devices.values()
            if reference.lower() in (d.unique_id.lower(), d.host.lower()) and reference
        ]
        if len(matches) == 1:
            return matches[0]
        if matches:
            names = ", ".join(sorted(d.name for d in matches))
            raise ConfigurationError(f"{reference!r} matches several devices: {names}")
        raise ConfigurationError(
            f"no saved device {reference!r}; see 'u2pctl devices list' or use --host"
        )

    def select(
        self, *, hosts: Sequence[str] = (), devices: Sequence[str] = (), all_devices: bool = False
    ) -> list[DeviceEntry]:
        """Resolve the global target options into a sorted, duplicate-free device list."""
        chosen: dict[str, DeviceEntry] = {}
        if all_devices:
            if not self.devices:
                raise ConfigurationError("--all: no devices are saved; add one with 'devices add'")
            chosen.update(self.devices)
        for reference in devices:
            entry = self.find(reference)
            chosen[entry.name] = entry
        for host in hosts:
            entry = next((d for d in self.devices.values() if d.host == host), None) or DeviceEntry(
                name=host, host=host
            )
            chosen[entry.name] = entry
        if not chosen:
            if self.default_device:
                chosen[self.default_device] = self.find(self.default_device)
            elif len(self.devices) == 1:
                chosen.update(self.devices)
            else:
                raise ConfigurationError(
                    "no target: pass --host, --device or --all"
                    + (" (several devices are saved)" if self.devices else "")
                )
        return [chosen[name] for name in sorted(chosen)]


class DeviceSkipped(Exception):
    """Raised by a fleet operation that has nothing to do on a device."""


@dataclass
class DeviceResult:
    """What one device did in a fleet operation."""

    device: str
    host: str
    status: str
    data: Any = None
    error: str = ""
    error_type: str = ""
    exit_code: int = 0


def run_fleet(
    entries: Sequence[DeviceEntry],
    operation: Callable[[DeviceEntry], T],
    *,
    concurrency: int = 3,
) -> list[DeviceResult]:
    """Run ``operation`` once per device, at most ``concurrency`` at a time.

    Devices that share a host run one after the other. A failure on one device is
    recorded and does not stop the others. Results come back in device-name order.
    """
    locks: dict[str, threading.Lock] = {e.host.lower(): threading.Lock() for e in entries}

    def run(entry: DeviceEntry) -> DeviceResult:
        with locks[entry.host.lower()]:
            try:
                return DeviceResult(entry.name, entry.host, "ok", operation(entry))
            except DeviceSkipped as exc:
                return DeviceResult(entry.name, entry.host, "skipped", error=str(exc))
            except UltimateError as exc:
                return DeviceResult(
                    entry.name,
                    entry.host,
                    "failed",
                    error=str(exc),
                    error_type=type(exc).__name__,
                    exit_code=int(exc.exit_code),
                )

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        results = list(pool.map(run, entries))
    return sorted(results, key=lambda r: r.device)
