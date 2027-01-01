"""The state of one simulated Ultimate device. No networking lives here."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import images

PRODUCTS = {
    "u2": "Ultimate II",
    "u2p": "Ultimate II+",
    "u2pl": "Ultimate II+L",
    "u64": "Ultimate 64",
    "u64e": "Ultimate 64 Elite",
    "u64e2": "Ultimate 64-II",
}
HOSTNAMES = {
    "u2": "Ultimate-II",
    "u2p": "Ultimate-IIp",
    "u2pl": "Ultimate-IIpL",
    "u64": "Ultimate-64",
    "u64e": "Ultimate-64-Elite",
    "u64e2": "Ultimate-64-II",
}
U64_MODELS = ("u64", "u64e", "u64e2")

EN_DIS = ["Disabled", "Enabled"]
YES_NO = ["No", "Yes"]


def version_tuple(version: str) -> tuple[int, int]:
    major, _, rest = version.partition(".")
    digits = ""
    for char in rest:
        if not char.isdigit():
            break
        digits += char
    return int(major), int(digits or 0)


def _enum(values: list[str], default: int) -> dict[str, Any]:
    return {"kind": "enum", "values": values, "default": values[default]}


def _value(low: int, high: int, default: int, fmt: str = "%d") -> dict[str, Any]:
    return {"kind": "value", "min": low, "max": high, "default": default, "format": fmt}


def _string(default: str, kind: str = "string") -> dict[str, Any]:
    return {"kind": kind, "default": default}


def _drive_settings(bus_id: int, powered: int) -> dict[str, dict[str, Any]]:
    return {
        "Drive": _enum(EN_DIS, powered),
        "Drive Type": _enum(["1541", "1571", "1581"], 0),
        "Drive Bus ID": _value(8, 11, bus_id),
        "ROM for 1541 mode": _string("1541.rom"),
        "ROM for 1571 mode": _string("1571.rom"),
        "ROM for 1581 mode": _string("1581.rom"),
        "Extra RAM": _enum(EN_DIS, 0),
        "Disk swap delay": _value(1, 10, 1, "%d00 ms"),
        "Resets when C64 resets": _enum(YES_NO, 1),
        "Freezes in menu": _enum(YES_NO, 1),
        "GCR Save Align Tracks": _enum(YES_NO, 1),
        "Leave Menu on Mount": _enum(YES_NO, 1),
    }


def build_catalogue(
    model: str, firmware: str, hostname: str
) -> dict[str, dict[str, dict[str, Any]]]:
    """Configuration categories and item definitions of a simulated device.

    Item names are taken from firmware sources; the catalogue is a subset of a real one.
    """
    network: dict[str, dict[str, Any]] = {
        "Host Name": _string(hostname),
        "Unique ID": {"kind": "strfunc", "default": "Default", "presets": ["Default", "None"]},
    }
    if version_tuple(firmware) >= (3, 12):
        network["Network Password"] = _string("", "password")
        network["Ultimate Ident Service"] = _enum(EN_DIS, 1)
        network["Ultimate DMA Service"] = _enum(EN_DIS, 1)
        network["Telnet Remote Menu Service"] = _enum(EN_DIS, 1)
        network["FTP File Service"] = _enum(EN_DIS, 1)
        network["Web Remote Control Service"] = _enum(EN_DIS, 1)
    network["SNTP Enable"] = _enum(EN_DIS, 1)
    network["Time Server 1"] = _string("pool.ntp.org")
    catalogue = {
        "C64 and Cartridge Settings": {
            "Fast Reset": _enum(EN_DIS, 0),
            "RAM Expansion Unit": _enum(EN_DIS, 0),
            "REU Preload Image": _string("/Usb0/preload.reu"),
            "DMA Load Mimics ID:": _value(8, 31, 8),
            "Kernal Shadow RAM": _enum(EN_DIS, 1),
            "Command Interface": _enum(EN_DIS, 0),
        },
        "Network Settings": network,
        "Ethernet Settings": {
            "Use DHCP": _enum(EN_DIS, 1),
            "Static IP": _string("192.168.2.64"),
            "Static Netmask": _string("255.255.255.0"),
            "Static Gateway": _string("192.168.2.1"),
            "Static DNS": _string("8.8.8.8"),
        },
        "User Interface Settings": {
            "Color Scheme": _enum(["Standard Blue", "Ultimate Black", "C128 Style"], 0),
        },
        "Drive A Settings": _drive_settings(8, 1),
        "Drive B Settings": _drive_settings(9, 0),
    }
    if model in U64_MODELS:
        catalogue["U64 Specific Settings"] = {"System Mode": _enum(["PAL", "NTSC"], 0)}
        catalogue["User Interface Settings"]["Interface Type"] = _enum(
            ["Freeze", "Overlay on HDMI"], 0
        )
    return catalogue


@dataclass
class Fault:
    """An injected failure. ``match`` limits it to operations containing that text."""

    name: str
    match: str = ""
    count: int | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Drive:
    enabled: bool
    image_file: str = ""
    image_path: str = ""
    mode: str = ""
    rom_override: str = ""


class DeviceState:
    """Everything a simulated device remembers. Guarded by one lock."""

    def __init__(
        self,
        root: Path,
        *,
        model: str = "u2p",
        firmware: str = "3.14d",
        hostname: str | None = None,
        unique_id: str = "A1B2C3",
        password: str = "",
        storage_limit: int | None = None,
    ) -> None:
        if model not in PRODUCTS:
            raise ValueError(f"unknown model {model!r}")
        self.lock = threading.RLock()
        self.root = root
        self.model = model
        self.firmware = firmware
        self.serial_id = unique_id
        self.storage_limit = storage_limit
        self.fpga_version = "11F"
        self.core_version = "1.49"
        self.git_commit_hash = "0000sim0"
        pairs = [unique_id[i : i + 2] for i in range(0, 6, 2)]
        self.ethernet_mac = ":".join(["02", "15", "41", *pairs]).upper()
        self.catalogue = build_catalogue(
            model, firmware, hostname or f"{HOSTNAMES[model]}-{unique_id}"
        )
        self.current = self._defaults()
        if password:
            self.current["Network Settings"]["Network Password"] = password
        self.flash = copy.deepcopy(self.current)
        self.drives: dict[str, Drive] = {}
        self.machine_state = "running"
        self.powered = True
        self.updater_active = False
        self.events: list[dict[str, Any]] = []
        self.faults: list[Fault] = []
        self.request_count = 0
        self.memory = bytearray(0x10000)
        self._pending_version = firmware
        for name in ("Usb0", "Flash", "Temp"):
            (root / name).mkdir(parents=True, exist_ok=True)
        self._boot()

    def _defaults(self) -> dict[str, dict[str, Any]]:
        return {
            category: {item: definition["default"] for item, definition in items.items()}
            for category, items in self.catalogue.items()
        }

    def _boot(self) -> None:
        self.drives = {
            "a": Drive(self.current["Drive A Settings"]["Drive"] == "Enabled"),
            "b": Drive(self.current["Drive B Settings"]["Drive"] == "Enabled"),
        }
        self.machine_state = "running"
        self.updater_active = False

    @property
    def product(self) -> str:
        return PRODUCTS[self.model]

    @property
    def password(self) -> str:
        return str(self.current["Network Settings"].get("Network Password", ""))

    @property
    def hostname(self) -> str:
        return str(self.current["Network Settings"]["Host Name"])

    @property
    def unique_id(self) -> str:
        configured = str(self.current["Network Settings"]["Unique ID"])
        if configured == "None":
            return ""
        return self.serial_id if configured == "Default" else configured

    @property
    def has_rest(self) -> bool:
        return version_tuple(self.firmware) >= (3, 11)

    def menu_header(self) -> str:
        if self.model in U64_MODELS:
            text = f"{self.product} (V{self.core_version}) {self.firmware}"
        else:
            text = f"{self.product} {self.firmware} ({self.fpga_version})"
        return f"*** {text} ***"

    def record(self, kind: str, **detail: Any) -> None:
        self.events.append({"event": kind, **detail})

    def take_fault(self, name: str, operation: str = "") -> Fault | None:
        """Return a matching active fault and use up one of its occurrences."""
        with self.lock:
            for fault in self.faults:
                if fault.name != name or (fault.match and fault.match not in operation):
                    continue
                if fault.count is not None:
                    fault.count -= 1
                    if fault.count <= 0:
                        self.faults.remove(fault)
                return fault
        return None

    def power_off(self) -> None:
        with self.lock:
            self.powered = False
            self.record("power_off")

    def power_on(self) -> None:
        """Volatile settings are lost; the device boots from what flash holds."""
        with self.lock:
            self.current = copy.deepcopy(self.flash)
            self.powered = True
            self._boot()
            self.record("power_on")

    def power_on_after(self, seconds: float) -> None:
        timer = threading.Timer(seconds, self.power_on)
        timer.daemon = True
        timer.start()

    def stale_categories(self) -> list[str]:
        return [c for c in self.catalogue if self.current[c] != self.flash[c]]

    def used_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    def resolve(self, path: str, cwd: str = "/") -> Path | None:
        """Map a device path to the backing directory, or None if it would leave it."""
        parts: list[str] = [] if path.startswith("/") else [p for p in cwd.split("/") if p]
        for part in path.replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if parts:
                    parts.pop()
                continue
            parts.append(part)
        target = self.root.joinpath(*parts)
        return target if target.resolve().is_relative_to(self.root.resolve()) else None

    def start_update(self, path: str) -> str:
        """Simulate choosing 'Run Update' on a staged file at the device.

        Returns an empty string when the updater starts, else the popup text the real
        menu would show. While the updater runs no network service answers.
        """
        with self.lock:
            target = self.resolve(path)
            if target is None or not target.is_file():
                return "FILE DOESN'T EXIST"
            extension = target.suffix.lstrip(".").lower()
            try:
                family, version = images.read_image(target.read_bytes())
            except ValueError as exc:
                return str(exc)
            if extension == "cfw":
                if family and family != images.FAMILIES[self.model]:
                    return "Wrong Product Family"
            elif extension != images.EXTENSIONS[self.model] or family is not None:
                return "Not an update file for this product"
            self.updater_active = True
            self.powered = False
            self.record("updater_started", path=path, version=version)
            self._pending_version = version
            return ""

    def finish_update(self, *, flash: bool = True) -> None:
        """Answer the updater's 'Flash Runtime?' prompt and power-cycle the device."""
        with self.lock:
            if not self.updater_active:
                raise ValueError("the updater is not running")
            if flash:
                mismatch = self.take_fault("firmware_mismatch")
                self.firmware = (
                    str(mismatch.params.get("version", self.firmware))
                    if mismatch
                    else self._pending_version
                )
                hostname = self.flash["Network Settings"]["Host Name"]
                old_flash = self.flash
                self.catalogue = build_catalogue(self.model, self.firmware, hostname)
                self.flash = self._defaults()
                for category, items in self.flash.items():
                    for item in items:
                        if item in old_flash.get(category, {}):
                            items[item] = old_flash[category][item]
                self.record("firmware_flashed", version=self.firmware)
            self.power_on()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "model": self.model,
                "product": self.product,
                "firmware": self.firmware,
                "hostname": self.hostname,
                "unique_id": self.unique_id,
                "powered": self.powered,
                "updater_active": self.updater_active,
                "machine_state": self.machine_state,
                "password_set": bool(self.password),
                "stale_categories": self.stale_categories(),
                "current": copy.deepcopy(self.current),
                "flash": copy.deepcopy(self.flash),
                "drives": {n: vars(d).copy() for n, d in self.drives.items()},
                "faults": [vars(f).copy() for f in self.faults],
                "events": list(self.events),
            }
