"""The device client: one object per Ultimate, composing the transports."""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import Any

import httpx

from .capabilities import Capability, require
from .exceptions import ApiError, ConfigurationError, ProtocolError
from .models import DeviceInfo, DriveInfo
from .transports.ftp import FtpTransport
from .transports.rest import RestResult, RestTransport
from .transports.tcp import LegacyTcpClient

ConfigValue = str | int
ConfigTree = dict[str, dict[str, ConfigValue]]

DRIVE_NAMES = ("a", "b", "softiec")
MOUNT_MODES = ("readwrite", "readonly", "unlinked")
IMAGE_TYPES = ("d64", "g64", "d71", "g71", "d81")
DRIVE_MODES = ("1541", "1571", "1581")
RUNNERS = {".prg": "run_prg", ".crt": "run_crt", ".sid": "sidplay", ".mod": "modplay"}
MAX_WRITEMEM_URL_BYTES = 128


def drive_name(name: str) -> str:
    lowered = name.lower()
    if lowered not in DRIVE_NAMES:
        raise ConfigurationError(f"unknown drive {name!r}; choose one of {', '.join(DRIVE_NAMES)}")
    return lowered


class UltimateClient:
    """Talks to one Ultimate device.

    Ports default to those of real hardware; the simulator uses others. ``http_transport``
    replaces the HTTP layer, which is how unit tests run without a socket.
    """

    def __init__(
        self,
        host: str,
        *,
        password: str | None = None,
        http_port: int = 80,
        ftp_port: int = 21,
        tcp_port: int = 64,
        timeout: float = 5.0,
        retries: int = 2,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.host = host
        self.ftp_port = ftp_port
        self.tcp_port = tcp_port
        self.timeout = timeout
        self._password = password
        self.rest = RestTransport(
            host,
            port=http_port,
            password=password,
            timeout=timeout,
            retries=retries,
            transport=http_transport,
        )
        self._info: DeviceInfo | None = None

    def __repr__(self) -> str:
        return f"UltimateClient(host={self.host!r})"

    def __enter__(self) -> UltimateClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self.rest.close()

    def ftp(self, *, timeout: float | None = None) -> FtpTransport:
        return FtpTransport(
            self.host,
            port=self.ftp_port,
            password=self._password,
            timeout=timeout or max(self.timeout, 10.0),
        )

    def legacy(self) -> LegacyTcpClient:
        return LegacyTcpClient(
            self.host, port=self.tcp_port, password=self._password, timeout=self.timeout
        )

    def _require(self, capability: Capability) -> None:
        info = self.info(cached=True)
        require(capability, info.model, info.version)

    def api_version(self) -> str:
        return str(self.rest.call("GET", "version").data.get("version", ""))

    def info(self, *, cached: bool = False) -> DeviceInfo:
        if not cached or self._info is None:
            data = self.rest.call("GET", "info").data
            if not {"product", "firmware_version"} <= data.keys():
                raise ProtocolError(f"{self.host}: /v1/info lacks product or firmware_version")
            self._info = DeviceInfo.from_json(data)
        return self._info

    def config_categories(self) -> list[str]:
        return [str(c) for c in self.rest.call("GET", "configs").data.get("categories", [])]

    def config_category(self, category: str) -> dict[str, ConfigValue]:
        """Current values of one category, addressed by its exact name."""
        return self._category(category)

    def config_details(self, category: str) -> dict[str, dict[str, Any]]:
        """Every item of a category with its current value, default and accepted values."""
        return self._category(category, "*")

    def _category(self, category: str, *items: str) -> dict[str, Any]:
        data = self.rest.call("GET", "configs", path=[category, *items]).data
        return dict(_exact(data, category, "configuration category"))

    def config_all(self) -> ConfigTree:
        return {name: self.config_category(name) for name in self.config_categories()}

    def config_apply(self, values: Mapping[str, Mapping[str, ConfigValue]]) -> list[str]:
        """Set items by exact name, one request per category.

        Returns the device's error messages. The device applies every item it accepts even
        when others in the same request are refused, so an error list does not mean that
        nothing changed.
        """
        errors: list[str] = []
        for category, items in values.items():
            if not items:
                continue
            try:
                self.rest.call("POST", "configs", json_body={category: dict(items)})
            except ApiError as exc:
                errors.extend(exc.errors or [str(exc)])
        return errors

    def config_set(self, category: str, item: str, value: ConfigValue) -> None:
        errors = self.config_apply({category: {item: value}})
        if errors:
            raise ApiError(400, errors, f"set {category}/{item}")

    def config_save_to_flash(self) -> list[str]:
        """Persist the settings in memory. Returns the categories that were written."""
        data = self.rest.call("PUT", "configs", command="save_to_flash").data
        return [str(c) for c in data.get("written", [])]

    def config_load_from_flash(self) -> None:
        self.rest.call("PUT", "configs", command="load_from_flash")

    def config_reset_to_default(self) -> None:
        self.rest.call("PUT", "configs", command="reset_to_default")

    def drives(self) -> list[DriveInfo]:
        drives: list[DriveInfo] = []
        for entry in self.rest.call("GET", "drives").data.get("drives", []):
            for name, value in entry.items():
                drives.append(DriveInfo.from_json(name, value))
        return drives

    def drive_mount(
        self, drive: str, image: str, *, image_type: str | None = None, mode: str | None = None
    ) -> None:
        """Mount an image that is already on the device."""
        self.rest.call(
            "PUT",
            "drives",
            path=[drive_name(drive)],
            command="mount",
            params={"image": image, **_mount_params(image_type, mode)},
        )

    def drive_mount_upload(
        self, drive: str, image: Path, *, image_type: str | None = None, mode: str | None = None
    ) -> None:
        """Send a local image to the device and mount it."""
        self.rest.call(
            "POST",
            "drives",
            path=[drive_name(drive)],
            command="mount",
            params=_mount_params(image_type, mode),
            upload=(image.name, image.read_bytes()),
            timeout=max(self.timeout, 30.0),
        )

    def drive_command(self, drive: str, command: str) -> None:
        if command not in ("reset", "remove", "unlink", "on", "off"):
            raise ConfigurationError(f"unknown drive command {command!r}")
        self.rest.call("PUT", "drives", path=[drive_name(drive)], command=command)

    def drive_set_mode(self, drive: str, mode: str) -> None:
        if mode not in DRIVE_MODES:
            raise ConfigurationError(f"drive mode must be one of {', '.join(DRIVE_MODES)}")
        if mode != "1541":
            self._require(Capability.MULTI_DRIVE_MODES)
        self.rest.call(
            "PUT", "drives", path=[drive_name(drive)], command="set_mode", params={"mode": mode}
        )

    def drive_load_rom(self, drive: str, rom: str) -> None:
        self.rest.call(
            "PUT", "drives", path=[drive_name(drive)], command="load_rom", params={"file": rom}
        )

    def machine(self, command: str) -> None:
        """``reset`` and ``reboot`` act on the C64; ``reboot`` also restarts the cartridge."""
        if command not in ("reset", "reboot", "pause", "resume", "poweroff", "menu_button"):
            raise ConfigurationError(f"unknown machine command {command!r}")
        if command == "poweroff":
            self._require(Capability.POWEROFF)
        self.rest.call("PUT", "machine", command=command)

    def read_memory(self, address: int, length: int = 256) -> bytes:
        _check_range(address, length)
        return self.rest.call(
            "GET",
            "machine",
            command="readmem",
            params={"address": f"{address:04X}", "length": length},
        ).content

    def write_memory(self, address: int, data: bytes) -> None:
        _check_range(address, len(data))
        params = {"address": f"{address:04X}"}
        if len(data) <= MAX_WRITEMEM_URL_BYTES:
            self.rest.call(
                "PUT", "machine", command="writemem", params={**params, "data": data.hex().upper()}
            )
        else:
            self.rest.call(
                "POST", "machine", command="writemem", params=params, upload=("memory.bin", data)
            )

    def run(self, file: str, *, load_only: bool = False, song: int | None = None) -> str:
        """Start a file that is on the device, choosing the runner by its extension."""
        runner = _runner(file, load_only)
        params: dict[str, Any] = {"file": file}
        if runner == "sidplay" and song is not None:
            params["songnr"] = song
        self.rest.call("PUT", "runners", command=runner, params=params)
        return runner

    def run_upload(self, file: Path, *, load_only: bool = False, song: int | None = None) -> str:
        """Send a local file to the device and start it."""
        runner = _runner(file.name, load_only)
        params = {"songnr": song} if runner == "sidplay" and song is not None else {}
        self.rest.call(
            "POST",
            "runners",
            command=runner,
            params=params,
            upload=(file.name, file.read_bytes()),
            timeout=max(self.timeout, 30.0),
        )
        return runner

    def file_info(self, path: str) -> dict[str, Any]:
        result: RestResult = self.rest.call("GET", "files", path=[path], command="info")
        return dict(result.data.get("files", {}))

    def create_disk_image(
        self, path: str, *, tracks: int | None = None, diskname: str | None = None
    ) -> None:
        """Create an empty image; the type follows the extension (d64, d71, d81, dnp)."""
        kind = posixpath.splitext(path)[1].lstrip(".").lower()
        if kind not in ("d64", "d71", "d81", "dnp"):
            raise ConfigurationError("disk image must end in .d64, .d71, .d81 or .dnp")
        if kind == "dnp" and tracks is None:
            raise ConfigurationError("a .dnp image needs a track count (1-255)")
        params = {"tracks": tracks if kind in ("d64", "dnp") else None, "diskname": diskname}
        self.rest.call("PUT", "files", path=[path], command=f"create_{kind}", params=params)


def _exact(data: Mapping[str, Any], name: str, what: str) -> Mapping[str, Any]:
    """The firmware matches names as case-blind patterns; keep only the one asked for."""
    for key, value in data.items():
        if key != "errors" and key.lower() == name.lower() and isinstance(value, dict):
            return value
    raise ApiError(404, [f"no {what} named {name!r}"], f"read {name}")


def _mount_params(image_type: str | None, mode: str | None) -> dict[str, str | None]:
    if image_type is not None and image_type not in IMAGE_TYPES:
        raise ConfigurationError(f"image type must be one of {', '.join(IMAGE_TYPES)}")
    if mode is not None and mode not in MOUNT_MODES:
        raise ConfigurationError(f"mount mode must be one of {', '.join(MOUNT_MODES)}")
    return {"type": image_type, "mode": mode}


def _runner(name: str, load_only: bool) -> str:
    extension = posixpath.splitext(name)[1].lower()
    runner = RUNNERS.get(extension)
    if runner is None:
        raise ConfigurationError(
            f"cannot run {name!r}: supported types are {', '.join(sorted(RUNNERS))}"
        )
    if load_only:
        if runner != "run_prg":
            raise ConfigurationError("load-only is available for .prg files")
        return "load_prg"
    return runner


def _check_range(address: int, length: int) -> None:
    if not 0 <= address <= 0xFFFF or length < 1 or address + length > 0x10000:
        raise ConfigurationError("memory range must lie within $0000-$FFFF")
