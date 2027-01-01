"""Damaged or hand-edited input must surface as the library's own errors."""

from __future__ import annotations

import httpx
import pytest

from u2pctl import UltimateClient
from u2pctl.backup import parse_backup
from u2pctl.discovery import Target
from u2pctl.exceptions import ConfigurationError, FirmwareError, ProtocolError, TransferError
from u2pctl.firmware import FirmwareStore, UpgradeState
from u2pctl.fleet import FleetConfig
from u2pctl.models import Model
from u2pctl.settings import Plan, apply_plan
from u2pctl.transports.ftp import safe_local_name


@pytest.mark.parametrize("body", [{"errors": []}, {"errors": [], "product": "Ultimate II+"}])
def test_info_without_required_fields_is_a_protocol_error(body):
    client = UltimateClient(
        "h", http_transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    )
    with pytest.raises(ProtocolError, match="lacks product or firmware_version"):
        client.info()


@pytest.mark.parametrize("model", ["toaster", None, 7])
def test_backup_with_unknown_model_reads_as_unknown(model):
    backup = parse_backup(
        {
            "format": "u2pctl-config-backup",
            "schema_version": 1,
            "device": {"model": model},
            "config": {"Drive A Settings": {"Drive": "Enabled"}},
        }
    )
    assert backup.model is Model.UNKNOWN


@pytest.mark.parametrize(
    "text",
    [
        "[devices]\nx = 1\n",
        '[defaults]\ntimeout = "fast"\n',
        'devices = "none"\n',
        '[devices.a]\nhost = "h"\nhttp_port = "eighty"\n',
        "[devices.a]\nhost = 5\n",
    ],
)
def test_wrongly_typed_fleet_file_is_a_configuration_error(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigurationError, match=r"config\.toml"):
        FleetConfig.load(path)


@pytest.mark.parametrize("content", ["{", "[]", '{"releases": [{"archive": "x"}]}'])
def test_damaged_release_cache_is_reported(tmp_path, content):
    (tmp_path / "releases.json").write_text(content, encoding="utf-8")
    with pytest.raises(FirmwareError, match="damaged"):
        FirmwareStore(tmp_path).releases(offline=True)


@pytest.mark.parametrize("content", ["{", '{"status": "NOPE"}', '{"device": "a"}'])
def test_damaged_upgrade_state_is_reported(tmp_path, monkeypatch, content):
    monkeypatch.setenv("U2PCTL_STATE_DIR", str(tmp_path))
    path = UpgradeState.path_for("a")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(FirmwareError, match="damaged"):
        UpgradeState.load("a")


@pytest.mark.parametrize("name", ["CON", "con.txt", "NUL.d64", "COM1", "lpt9.prg", "aux. "])
def test_windows_device_names_are_refused(name):
    with pytest.raises(TransferError):
        safe_local_name(name)


@pytest.mark.parametrize("name", ["CONSOLE.prg", "COM10.d64", "nul_sound.sid", "a.CON"])
def test_names_that_only_resemble_device_names_are_kept(name):
    assert safe_local_name(name) == name


@pytest.mark.parametrize(
    ("product", "model"),
    [
        ("Ultimate II Plus L", Model.U2PL),
        ("Ultimate II+L 3.16", Model.U2PL),
        ("Ultimate II Plus", Model.U2P),
        ("Ultimate II+ 3.16 (11F)", Model.U2P),
    ],
)
def test_spelled_out_plus_models(product, model):
    assert Model.from_product(product) is model


def test_target_with_trailing_colon():
    assert Target.parse("host:") == Target("host", 64)


def test_empty_plan_never_writes_flash():
    class Refusing:
        def __getattr__(self, name):
            raise AssertionError(f"device contacted: {name}")

    report = apply_plan(Refusing(), Plan(), save=True)
    assert report.ok and report.saved_to_flash is None
