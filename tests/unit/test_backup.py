"""The configuration backup document and atomic writes."""

from __future__ import annotations

import json

import pytest

from u2pctl import __version__
from u2pctl.backup import (
    FORMAT,
    SCHEMA_VERSION,
    Backup,
    atomic_write,
    create_backup,
    load_backup,
    parse_backup,
)
from u2pctl.exceptions import ConfigurationError
from u2pctl.models import DeviceInfo, Model

TREE = {
    "Network Settings": {
        "Host Name": "den",
        "Network Password": "hunter2",
        "SNTP Enable": "Enabled",
    },
    "WiFi settings": {"Passphrase": "letmein", "SSID": "cellar"},
    "Drive A Settings": {"Drive Bus ID": 8},
}


@pytest.fixture(name="device")
def device_fixture(recorder, info_of):
    answers = {"GET /v1/info": info_of["u2p"], "GET /v1/configs": {"categories": list(TREE)}}
    for category, items in TREE.items():
        answers[f"GET /v1/configs/{category.replace(' ', '%20')}"] = {category: items}
    return recorder(answers).client()


def _document(**changes):
    document = Backup(config={"A": {"x": 1}}).to_json()
    document.update(changes)
    return document


def test_backup_leaves_secrets_out_by_default(device):
    backup = create_backup(device)
    text = backup.dumps()
    assert "hunter2" not in text and "letmein" not in text
    assert backup.redacted == ["Network Settings/Network Password", "WiFi settings/Passphrase"]
    assert backup.includes_secrets is False
    assert backup.config["Network Settings"] == {"Host Name": "den", "SNTP Enable": "Enabled"}
    assert backup.device == {
        "product": "Ultimate II+",
        "model": "u2p",
        "firmware_version": "3.14d",
        "fpga_version": "11F",
        "core_version": "",
        "hostname": "Ultimate-IIp-A1B2C3",
        "unique_id": "A1B2C3",
    }
    assert backup.tool_version == __version__ and backup.model is Model.U2P
    assert backup.created_utc.endswith("Z") and len(backup.created_utc) == 20


def test_backup_with_secrets_says_so(device):
    backup = create_backup(device, include_secrets=True)
    assert backup.config == TREE
    assert backup.includes_secrets is True and not backup.redacted


def test_round_trip_through_a_file(device, tmp_path):
    backup = create_backup(device)
    path = tmp_path / "nested" / "den.json"
    atomic_write(path, backup.dumps())
    document = json.loads(path.read_text())
    assert (document["format"], document["schema_version"]) == (FORMAT, SCHEMA_VERSION)
    assert document["kind"] == "configuration"
    assert load_backup(path) == backup


def test_bare_tree_is_accepted():
    backup = parse_backup({"Drive A Settings": {"Drive Bus ID": 9, "Drive": "Enabled"}})
    assert backup.config == {"Drive A Settings": {"Drive Bus ID": 9, "Drive": "Enabled"}}
    assert (backup.device, backup.redacted, backup.includes_secrets) == ({}, [], False)
    assert backup.model is Model.UNKNOWN
    assert not parse_backup({}).config


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "not a JSON object"),
        ("text", "not a JSON object"),
        (_document(format="something-else"), "not a u2pctl configuration backup"),
        (_document(schema_version=SCHEMA_VERSION + 1), "schema 2 is not supported"),
        (_document(schema_version=str(SCHEMA_VERSION)), "is not supported"),
        ({"format": FORMAT}, "is not supported"),
        (_document(config=None), "'config' must map categories"),
        (_document(config=[["A", {}]]), "'config' must map categories"),
        (_document(config={"A": "flat"}), "category 'A' must be an object"),
        (_document(config={"A": {"x": True}}), "A/x must be a string or an integer"),
        (_document(config={"A": {"x": 1.5}}), "A/x must be a string or an integer"),
        (_document(config={"A": {"x": None}}), "A/x must be a string or an integer"),
        (_document(config={"A": {"x": ["1"]}}), "A/x must be a string or an integer"),
        ({"A": {"x": {"nested": 1}}}, "A/x must be a string or an integer"),
        ({"A": 5}, "category 'A' must be an object"),
    ],
)
def test_parse_backup_rejects(data, message):
    with pytest.raises(ConfigurationError, match=message) as caught:
        parse_backup(data, "file.json")
    assert str(caught.value).startswith("file.json: ")


def test_parse_backup_normalises_metadata():
    backup = parse_backup(
        _document(device=["not", "a", "dict"], redacted=["A/p"], includes_secrets=1)
    )
    assert not backup.device and backup.redacted == ["A/p"] and backup.includes_secrets is True
    typed = parse_backup(_document(device={"model": "u64", "fpga_version": 122}))
    assert typed.device == {"model": "u64", "fpga_version": "122"} and typed.model is Model.U64


@pytest.mark.parametrize(
    ("content", "message"),
    [(None, "cannot read"), (b"{not json", "not valid JSON"), (b"\xff\xfe", "not valid JSON")],
)
def test_load_backup_reports_unreadable_files(tmp_path, content, message):
    path = tmp_path / "backup.json"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(ConfigurationError, match=message):
        load_backup(path)


@pytest.mark.parametrize(
    ("device", "fragments"),
    [
        ({"model": "u2p", "firmware_version": "3.14d", "unique_id": "A1B2C3"}, []),
        ({}, []),
        ({"model": "", "firmware_version": "", "unique_id": ""}, []),
        (
            {"model": "u64", "product": "Ultimate 64"},
            ["from a Ultimate 64, the device is a Ultimate II+"],
        ),
        ({"firmware_version": "3.11"}, ["taken on firmware 3.11, the device runs 3.14d"]),
        ({"unique_id": "FFFFFF"}, ["from device FFFFFF, not A1B2C3"]),
        (
            {"model": "u2pl", "firmware_version": "3.16", "unique_id": "0"},
            ["from a", "taken on firmware 3.16", "from device 0"],
        ),
    ],
)
def test_compatibility_warnings(info_of, device, fragments):
    warnings = Backup(config={}, device=device).compatibility_warnings(
        DeviceInfo.from_json(info_of["u2p"])
    )
    assert len(warnings) == len(fragments)
    for warning, fragment in zip(warnings, fragments, strict=True):
        assert fragment in warning


def test_unique_id_warning_needs_both_sides():
    info = DeviceInfo(product="Ultimate II+", firmware_version="3.14d")
    assert not Backup(config={}, device={"unique_id": "FFFFFF"}).compatibility_warnings(info)


def test_atomic_write_replaces_and_guards(tmp_path):
    path = tmp_path / "a" / "b" / "file.bin"
    atomic_write(path, b"\x00one")
    atomic_write(path, "two é")
    assert path.read_bytes() == "two é".encode()
    with pytest.raises(ConfigurationError, match="exists; pass --force"):
        atomic_write(path, "three", overwrite=False)
    assert path.read_text(encoding="utf-8") == "two é"
    atomic_write(tmp_path / "a" / "new.txt", "fresh", overwrite=False)
    assert sorted(p.name for p in path.parent.iterdir()) == ["file.bin"]
    assert sorted(p.name for p in (tmp_path / "a").iterdir()) == ["b", "new.txt"]


def test_atomic_write_cleans_up_after_a_failed_write(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("original")
    with pytest.raises(TypeError):
        atomic_write(path, 12345)
    with pytest.raises(OSError):
        atomic_write(tmp_path / "file.txt" / "below", "x")
    assert path.read_text() == "original"
    assert [p.name for p in tmp_path.iterdir()] == ["file.txt"]
