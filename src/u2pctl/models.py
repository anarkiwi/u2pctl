"""Typed records exchanged between the transports, the domain logic and the CLI."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from enum import Enum, StrEnum
from typing import Any

from .versions import FirmwareVersion


class Model(StrEnum):
    """Ultimate product variants, named after the firmware's own product table."""

    U2 = "u2"
    U2P = "u2p"
    U2PL = "u2pl"
    U64 = "u64"
    U64E = "u64e"
    U64E2 = "u64e2"
    UNKNOWN = "unknown"

    @property
    def product_name(self) -> str:
        return _PRODUCT_NAMES.get(self, "Ultimate")

    @property
    def is_u64_family(self) -> bool:
        return self in (Model.U64, Model.U64E, Model.U64E2)

    @classmethod
    def from_product(cls, product: str) -> Model:
        """Identify the model from a ``product`` or menu-header string."""
        text = re.sub(r"[\s\-_]+", " ", product).lower()
        text = (
            text.replace("1541 ", "").replace("plus", "+").replace(" +", "+").replace("+ l", "+l")
        )
        for needle, model in _PRODUCT_MATCH:
            if needle in text:
                return model
        return cls.UNKNOWN


_PRODUCT_NAMES = {
    Model.U2: "Ultimate II",
    Model.U2P: "Ultimate II+",
    Model.U2PL: "Ultimate II+L",
    Model.U64: "Ultimate 64",
    Model.U64E: "Ultimate 64 Elite",
    Model.U64E2: "Ultimate 64-II",
}
_PRODUCT_MATCH = (
    ("ultimate 64 ii", Model.U64E2),
    ("ultimate 64 elite ii", Model.U64E2),
    ("ultimate 64 elite", Model.U64E),
    ("ultimate 64", Model.U64),
    ("ultimate ii+l", Model.U2PL),
    ("ultimate ii+", Model.U2P),
    ("ultimate ii", Model.U2),
)


@dataclass(frozen=True)
class DeviceInfo:
    """The answer of ``GET /v1/info``."""

    product: str
    firmware_version: str
    fpga_version: str = ""
    core_version: str = ""
    hostname: str = ""
    unique_id: str = ""
    git_commit_hash: str = ""
    ethernet_mac: str = ""
    wifi_mac: str = ""

    @property
    def model(self) -> Model:
        return Model.from_product(self.product)

    @property
    def version(self) -> FirmwareVersion | None:
        return FirmwareVersion.try_parse(self.firmware_version)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DeviceInfo:
        names = {f.name for f in fields(cls)}
        return cls(**{k: str(v) for k, v in data.items() if k in names})


@dataclass(frozen=True)
class DiscoveredDevice:
    """One reply of the UDP ident service."""

    address: str
    port: int
    product: str = ""
    firmware_version: str = ""
    fpga_version: str = ""
    core_version: str = ""
    hostname: str = ""
    menu_header: str = ""
    unique_id: str = ""
    password_protected: bool = False

    @property
    def model(self) -> Model:
        return Model.from_product(self.product or self.menu_header)

    @property
    def identity(self) -> str:
        """What tells two devices apart: the unique id, else the address."""
        return self.unique_id or f"{self.address}:{self.port}"


@dataclass(frozen=True)
class DriveInfo:
    """One entry of ``GET /v1/drives``."""

    name: str
    enabled: bool
    bus_id: int
    type: str = ""
    rom: str = ""
    image_file: str = ""
    image_path: str = ""
    last_error: str = ""
    partitions: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_json(cls, name: str, data: dict[str, Any]) -> DriveInfo:
        names = {f.name for f in fields(cls)} - {"name"}
        return cls(name=name, **{k: v for k, v in data.items() if k in names})


@dataclass(frozen=True)
class RemoteEntry:
    """A file or directory on the device, as the FTP server lists it."""

    name: str
    is_dir: bool
    size: int = 0
    modified: str = ""


def to_jsonable(value: Any) -> Any:
    """Convert records, enums and paths into plain JSON types."""
    if is_dataclass(value) and not isinstance(value, type):
        return {k: to_jsonable(v) for k, v in asdict(value).items()}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [to_jsonable(v) for v in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)
