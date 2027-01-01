"""Product identification, records and the capability table."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

import pytest

from u2pctl import capabilities
from u2pctl.capabilities import Capability
from u2pctl.exceptions import UnsupportedOperationError
from u2pctl.models import (
    DeviceInfo,
    DiscoveredDevice,
    DriveInfo,
    Model,
    RemoteEntry,
    to_jsonable,
)
from u2pctl.versions import FirmwareVersion

V = FirmwareVersion.parse


@pytest.mark.parametrize(
    ("product", "model"),
    [
        ("Ultimate II", Model.U2),
        ("Ultimate II+", Model.U2P),
        ("Ultimate II+L", Model.U2PL),
        ("Ultimate 64", Model.U64),
        ("Ultimate 64 Elite", Model.U64E),
        ("Ultimate 64-II", Model.U64E2),
        ("Ultimate 64 Elite-II", Model.U64E2),
        ("1541 Ultimate II+ 3.14d", Model.U2P),
        ("1541 Ultimate II 3.10j", Model.U2),
        ("Ultimate II+ 3.16 (11F)", Model.U2P),
        ("Ultimate II+L 3.14 (11F)", Model.U2PL),
        ("*** Ultimate II+ 3.14d (11F) ***", Model.U2P),
        ("Ultimate 64 Elite (V1.49) 3.14d", Model.U64E),
        ("Ultimate 64 (V1.49) 3.14d", Model.U64),
        ("*** Ultimate 64-II (V1.49) 3.16 ***", Model.U64E2),
        ("ULTIMATE-II PLUS", Model.U2P),
        ("Ultimate", Model.UNKNOWN),
        ("Commodore 64", Model.UNKNOWN),
        ("", Model.UNKNOWN),
    ],
)
def test_model_from_product(product, model):
    assert Model.from_product(product) is model


@pytest.mark.parametrize("model", [m for m in Model if m is not Model.UNKNOWN])
def test_product_name_round_trips(model):
    assert Model.from_product(model.product_name) is model
    assert model.is_u64_family == model.value.startswith("u64")


def test_unknown_model_has_a_generic_name():
    assert Model.UNKNOWN.product_name == "Ultimate"
    assert not Model.UNKNOWN.is_u64_family


def test_device_info_from_json_ignores_unknown_keys_and_stringifies():
    info = DeviceInfo.from_json(
        {
            "product": "Ultimate 64 Elite",
            "firmware_version": "3.14d",
            "fpga_version": 122,
            "future_field": {"x": 1},
            "errors": [],
        }
    )
    assert info.model is Model.U64E
    assert info.version == V("3.14d")
    assert info.fpga_version == "122"
    assert (info.hostname, info.unique_id, info.wifi_mac) == ("", "", "")
    assert not hasattr(info, "future_field")


def test_device_info_with_unparseable_version():
    info = DeviceInfo.from_json({"product": "Mystery", "firmware_version": "nightly"})
    assert info.version is None and info.model is Model.UNKNOWN


def test_drive_info_from_json():
    drive = DriveInfo.from_json("a", {"enabled": True, "bus_id": 8, "type": "1541", "new": 1})
    assert drive == DriveInfo(name="a", enabled=True, bus_id=8, type="1541")
    assert not drive.partitions


def test_discovered_device_identity_and_model():
    by_id = DiscoveredDevice("10.0.0.5", 64, product="Ultimate II+ 3.16 (11F)", unique_id="AB12CD")
    by_address = DiscoveredDevice("10.0.0.6", 64, menu_header="*** Ultimate 64 (V1.49) 3.14d ***")
    assert (by_id.identity, by_id.model) == ("AB12CD", Model.U2P)
    assert (by_address.identity, by_address.model) == ("10.0.0.6:64", Model.U64)


def test_to_jsonable_converts_records_enums_and_containers():
    class Colour(Enum):
        RED = 1

    @dataclass
    class Wrapper:
        entry: RemoteEntry
        model: Model
        where: PurePosixPath

    value = {
        1: Wrapper(RemoteEntry("a.d64", False, 174848), Model.U2P, PurePosixPath("/Usb0")),
        "many": (1, 2.5, None, True, Colour.RED),
        "set": {"only"},
    }
    assert to_jsonable(value) == {
        "1": {
            "entry": {"name": "a.d64", "is_dir": False, "size": 174848, "modified": ""},
            "model": "u2p",
            "where": "/Usb0",
        },
        "many": [1, 2.5, None, True, 1],
        "set": ["only"],
    }
    assert to_jsonable(Wrapper) == str(Wrapper)


@pytest.mark.parametrize(
    ("capability", "model", "version", "expected"),
    [
        (Capability.REST_API, Model.U2P, "3.11", True),
        (Capability.REST_API, Model.U2P, "3.10j", False),
        (Capability.REST_API, Model.UNKNOWN, "3.11", True),
        (Capability.REST_API, Model.U2P, None, None),
        (Capability.UDP_IDENT, Model.U2, "3.9", False),
        (Capability.NETWORK_PASSWORD, Model.U64, "3.11", False),
        (Capability.NETWORK_PASSWORD, Model.U64, "3.12", True),
        (Capability.INFO_BUILD_FIELDS, Model.U2P, "3.14d", False),
        (Capability.INFO_BUILD_FIELDS, Model.U2P, "v3.15-3-gabc1234", True),
        (Capability.INFO_BUILD_FIELDS, Model.U2P, "3.15beta1", False),
        (Capability.MULTI_DRIVE_MODES, Model.U2, "3.16", False),
        (Capability.MULTI_DRIVE_MODES, Model.U2P, None, True),
        (Capability.MULTI_DRIVE_MODES, Model.UNKNOWN, "3.16", None),
        (Capability.POWEROFF, Model.U2P, "3.16", False),
        (Capability.POWEROFF, Model.U2PL, None, False),
        (Capability.POWEROFF, Model.U64E2, None, True),
        (Capability.POWEROFF, Model.UNKNOWN, "3.16", None),
        (Capability.DATA_STREAMS, Model.U64, "3.14", True),
        (Capability.DEBUG_REGISTER, Model.U2, "3.14", False),
    ],
)
def test_supports(capability, model, version, expected):
    parsed = V(version) if version else None
    assert capabilities.supports(capability, model, parsed) is expected
    if expected is False:
        with pytest.raises(UnsupportedOperationError, match=capability.value):
            capabilities.require(capability, model, parsed)
    else:
        capabilities.require(capability, model, parsed)


def test_capabilities_reports_every_capability():
    table = capabilities.capabilities(Model.U2P, V("3.14d"))
    assert set(table) == {c.value for c in Capability}
    assert table["rest_api"] is True and table["poweroff"] is False
    assert table["info_build_fields"] is False
    unknown = capabilities.capabilities(Model.UNKNOWN, None)
    assert unknown["poweroff"] is None and unknown["rest_api"] is None
