"""Read-only checks of a physical device: nothing here changes any state."""

from __future__ import annotations

import re

import pytest

from u2pctl.capabilities import Capability, supports
from u2pctl.discovery import Target, discover
from u2pctl.inventory import gather
from u2pctl.models import Model
from u2pctl.versions import FirmwareVersion

pytestmark = pytest.mark.hardware


def test_api_version(device):
    assert re.fullmatch(r"\d+\.\d+", device.api_version())


def test_info_shape(device):
    info = device.info()
    assert info.product
    assert info.model is not Model.UNKNOWN
    assert info.version is not None and info.version >= FirmwareVersion(3, 11)
    assert info.hostname
    has_build_fields = supports(Capability.INFO_BUILD_FIELDS, info.model, info.version)
    assert bool(info.ethernet_mac) == has_build_fields or not has_build_fields


def test_inventory_has_no_credentials(device, target):
    record = gather(device)
    assert record["host"] == target.host
    assert record["capabilities"]["rest_api"] is True
    assert not any(re.search("pass|secret", key, re.IGNORECASE) for key in record)
    assert target.password is None or target.password not in str(record)


def test_config_categories(device):
    categories = device.config_categories()
    assert categories and len(set(categories)) == len(categories)
    assert all(isinstance(name, str) and name for name in categories)
    assert "Network Settings" in categories


def test_every_category_reads_back_by_exact_name(device):
    for category in device.config_categories():
        items = device.config_category(category)
        assert all(isinstance(value, str | int) for value in items.values()), category


def test_category_details_describe_the_current_values(device):
    category = "Network Settings"
    values = device.config_category(category)
    details = device.config_details(category)
    assert set(details) == set(values)
    assert {item: detail["current"] for item, detail in details.items()} == values


def test_drives(device):
    drives = {drive.name: drive for drive in device.drives()}
    assert {"a", "b"} <= set(drives)
    for drive in drives.values():
        assert isinstance(drive.enabled, bool)
    assert all(8 <= drives[name].bus_id <= 11 for name in "ab")


def test_discovery_direct_to_the_host(device, target):
    result = discover(
        [Target(target.host, target.discovery_port)], timeout=min(target.timeout, 3.0)
    )
    if not result.devices:
        assert not result.malformed
        pytest.skip("no ident reply: the Ultimate Ident Service may be switched off")
    info = device.info()
    (found,) = result.devices
    assert found.firmware_version == info.firmware_version
    assert found.hostname == info.hostname
    assert found.model is info.model
    assert found.password_protected is (target.password is not None)


def test_ftp_root_listing(device):
    with device.ftp() as ftp:
        entries = ftp.listdir("/")
    names = [entry.name for entry in entries]
    assert names and len(set(names)) == len(names)
    assert all(entry.is_dir for entry in entries)


def test_legacy_socket_identify(device):
    with device.legacy() as legacy:
        title = legacy.identify()
    assert device.info().firmware_version in title
