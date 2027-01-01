"""Changes to volatile state of a physical device; each test puts back what it changed.

Nothing here saves settings to flash or touches firmware.
"""

from __future__ import annotations

import hashlib
import posixpath
import secrets

import pytest

from u2pctl.exceptions import ApiError

pytestmark = [pytest.mark.hardware, pytest.mark.hardware_mutating]

CATEGORY, ITEM = "User Interface Settings", "Color Scheme"


def test_volatile_setting_change_and_revert(device):
    try:
        detail = device.config_details(CATEGORY)[ITEM]
    except (ApiError, KeyError):
        pytest.skip(f"this firmware has no {CATEGORY}/{ITEM}")
    original = detail["current"]
    other = next(value for value in detail["values"] if value != original)
    try:
        device.config_set(CATEGORY, ITEM, other)
        assert device.config_category(CATEGORY)[ITEM] == other
    finally:
        device.config_set(CATEGORY, ITEM, original)
    assert device.config_category(CATEGORY)[ITEM] == original


def test_invalid_value_is_refused_and_changes_nothing(device):
    before = device.config_category(CATEGORY)
    if ITEM not in before:
        pytest.skip(f"this firmware has no {CATEGORY}/{ITEM}")
    with pytest.raises(ApiError):
        device.config_set(CATEGORY, ITEM, "no such colour scheme")
    assert device.config_category(CATEGORY) == before


def test_ftp_upload_verify_download_delete(device, target, tmp_path):
    name = f"u2pctl-hwtest-{secrets.token_hex(4)}.bin"
    remote = posixpath.join(target.scratch_dir, name)
    local = tmp_path / name
    local.write_bytes(secrets.token_bytes(4096))
    digest = hashlib.sha256(local.read_bytes()).hexdigest()
    with device.ftp() as ftp:
        before = {entry.name for entry in ftp.listdir(target.scratch_dir)}
        try:
            assert ftp.upload(local, remote, verify=True) == digest
            assert ftp.size(remote) == 4096
            assert ftp.download(remote, tmp_path / "copy.bin") == digest
        finally:
            if ftp.size(remote) is not None:
                ftp.remove(remote)
        assert {entry.name for entry in ftp.listdir(target.scratch_dir)} == before
    assert (tmp_path / "copy.bin").read_bytes() == local.read_bytes()
