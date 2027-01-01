"""Saved devices, target selection and fleet runs."""

from __future__ import annotations

import threading
import tomllib

import pytest

from u2pctl import fleet
from u2pctl.exceptions import (
    AuthenticationError,
    ConfigurationError,
    DeviceUnreachableError,
    ExitCode,
)
from u2pctl.fleet import DeviceEntry, DeviceSkipped, FleetConfig, run_fleet

CONFIG = """
[defaults]
timeout = 2
concurrency = 0
device = "den"
stage_dir = "/Usb1/fw"

[devices.den]
host = "192.168.1.64"
unique_id = "A1B2C3"
password_env = "DEN_PW"

[devices.attic]
host = "attic.lan"
http_port = 8064
ftp_port = 8021
"""


@pytest.fixture(name="config")
def config_fixture(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    return FleetConfig.load(path)


def _fleet(tmp_path, *entries, default=""):
    return FleetConfig(
        path=tmp_path / "config.toml", devices={e.name: e for e in entries}, default_device=default
    )


def test_load_reads_defaults_and_devices(config):
    assert (config.timeout, config.concurrency, config.default_device, config.stage_dir) == (
        2.0,
        1,
        "den",
        "/Usb1/fw",
    )
    assert config.devices == {
        "den": DeviceEntry("den", "192.168.1.64", password_env="DEN_PW", unique_id="A1B2C3"),
        "attic": DeviceEntry("attic", "attic.lan", http_port=8064, ftp_port=8021),
    }


def test_missing_file_is_an_empty_fleet(tmp_path):
    config = FleetConfig.load(tmp_path / "absent.toml")
    assert (config.devices, config.timeout, config.concurrency) == ({}, 5.0, 3)
    assert config.stage_dir == "/Usb0/firmware"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[devices.x\nhost=1", "cannot read"),
        (
            '[devices.x]\nhost = "h"\ncolour = "red"\nshape = 1',
            r"device x: unknown keys \['colour', 'shape'\]",
        ),
        ('[devices.x]\nunique_id = "AB"', "device x: no host"),
        ('[devices.x]\nname = "y"\nhost = "h"', "unknown keys"),
    ],
)
def test_load_rejects(tmp_path, text, message):
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(ConfigurationError, match=message):
        FleetConfig.load(path)


def test_save_and_load_round_trip(config, tmp_path):
    config.path = tmp_path / "sub" / "saved.toml"
    config.devices["sim"] = DeviceEntry(
        "sim", "127.0.0.1", password="plain", tcp_port=6464, discovery_port=6465, control_port=9000
    )
    config.save()
    assert FleetConfig.load(config.path) == config
    document = tomllib.loads(config.path.read_text(encoding="utf-8"))
    assert list(document["devices"]) == ["attic", "den", "sim"]
    assert document["devices"]["attic"] == {
        "host": "attic.lan",
        "http_port": 8064,
        "ftp_port": 8021,
    }
    assert document["defaults"] == {
        "timeout": 2.0,
        "concurrency": 1,
        "device": "den",
        "stage_dir": "/Usb1/fw",
    }


def test_save_omits_defaults(tmp_path):
    config = _fleet(tmp_path, DeviceEntry("a", "h"))
    config.save()
    assert tomllib.loads(config.path.read_text(encoding="utf-8")) == {
        "defaults": {"timeout": 5.0, "concurrency": 3},
        "devices": {"a": {"host": "h"}},
    }


def test_default_config_path(monkeypatch, tmp_path):
    monkeypatch.setenv(fleet.CONFIG_ENV, str(tmp_path / "mine.toml"))
    assert fleet.default_config_path() == tmp_path / "mine.toml"
    assert FleetConfig.load().path == tmp_path / "mine.toml"
    monkeypatch.delenv(fleet.CONFIG_ENV)
    assert fleet.default_config_path().name == "config.toml"
    assert fleet.default_config_path().parent.name == "u2pctl"


@pytest.mark.parametrize(
    ("reference", "name"),
    [("den", "den"), ("a1b2c3", "den"), ("192.168.1.64", "den"), ("ATTIC.LAN", "attic")],
)
def test_find(config, reference, name):
    assert config.find(reference).name == name


def test_find_prefers_the_alias_and_reports_ambiguity(tmp_path):
    config = _fleet(
        tmp_path,
        DeviceEntry("one", "shared.lan", http_port=8001),
        DeviceEntry("two", "shared.lan", http_port=8002),
        DeviceEntry("shared.lan", "elsewhere"),
    )
    assert config.find("shared.lan").host == "elsewhere"
    del config.devices["shared.lan"]
    with pytest.raises(ConfigurationError, match="matches several devices: one, two"):
        config.find("shared.lan")


@pytest.mark.parametrize("reference", ["nope", "", "192.168.1.6"])
def test_find_unknown(config, reference):
    with pytest.raises(ConfigurationError, match="no saved device"):
        config.find(reference)


@pytest.mark.parametrize(
    ("kwargs", "names"),
    [
        ({}, ["den"]),
        ({"all_devices": True}, ["attic", "den"]),
        ({"devices": ["attic"]}, ["attic"]),
        ({"devices": ["den", "A1B2C3", "attic"], "hosts": ["192.168.1.64"]}, ["attic", "den"]),
        ({"hosts": ["10.9.8.7", "attic.lan"]}, ["10.9.8.7", "attic"]),
        ({"all_devices": True, "hosts": ["zz.lan"]}, ["attic", "den", "zz.lan"]),
    ],
)
def test_select(config, kwargs, names):
    chosen = config.select(**kwargs)
    assert [e.name for e in chosen] == names
    assert all(e.host == e.name for e in chosen if e.name not in config.devices)


def test_select_adhoc_host_uses_hardware_ports(config):
    (entry,) = config.select(hosts=["10.9.8.7"])
    assert entry == DeviceEntry("10.9.8.7", "10.9.8.7")
    assert (entry.http_port, entry.ftp_port, entry.tcp_port) == (80, 21, 64)


def test_select_without_target(tmp_path):
    one, two = DeviceEntry("one", "h1"), DeviceEntry("two", "h2")
    assert _fleet(tmp_path, one).select() == [one]
    assert _fleet(tmp_path, one, two, default="two").select() == [two]
    with pytest.raises(ConfigurationError, match=r"no target.*\(several devices are saved\)"):
        _fleet(tmp_path, one, two).select()
    with pytest.raises(ConfigurationError, match=r"no target: pass --host, --device or --all$"):
        _fleet(tmp_path).select()
    with pytest.raises(ConfigurationError, match="--all: no devices are saved"):
        _fleet(tmp_path).select(all_devices=True)
    with pytest.raises(ConfigurationError, match="no saved device 'gone'"):
        _fleet(tmp_path, one, default="gone").select()


def test_resolve_password(monkeypatch):
    monkeypatch.delenv("U2PCTL_PASSWORD", raising=False)
    monkeypatch.delenv("DEN_PW", raising=False)
    from_env = DeviceEntry("den", "h", password_env="DEN_PW", password="ignored")
    with pytest.raises(
        ConfigurationError, match="device den: environment variable DEN_PW is not set"
    ):
        from_env.resolve_password()
    monkeypatch.setenv("DEN_PW", "from-env")
    assert from_env.resolve_password() == "from-env"
    monkeypatch.setenv("DEN_PW", "")
    assert from_env.resolve_password() == ""
    assert DeviceEntry("x", "h", password="stored").resolve_password() == "stored"
    assert DeviceEntry("x", "h").resolve_password() is None
    monkeypatch.setenv("U2PCTL_PASSWORD", "global")
    assert DeviceEntry("x", "h").resolve_password() == "global"
    assert DeviceEntry("x", "h", password="stored").resolve_password() == "stored"


def test_password_never_appears_in_repr(monkeypatch, recorder):
    monkeypatch.setenv("DEN_PW", "from-env")
    stored = DeviceEntry("x", "h", password="hunter2")
    from_env = DeviceEntry("den", "h", password_env="DEN_PW")
    rec = recorder()
    client = from_env.client(1.5, http_transport=rec.transport)
    client.api_version()
    assert rec.requests[0].headers["x-password"] == "from-env"
    for text in (
        repr(stored),
        repr(from_env),
        repr(client),
        repr(FleetConfig(path=None, devices={"x": stored})),
    ):
        assert "hunter2" not in text and "from-env" not in text


def test_entry_client_uses_the_saved_ports(recorder):
    rec = recorder()
    entry = DeviceEntry("sim", "127.0.0.1", http_port=8064, ftp_port=8021, tcp_port=6464)
    client = entry.client(1.5, http_transport=rec.transport)
    client.api_version()
    assert str(rec.requests[0].url) == "http://127.0.0.1:8064/v1/version"
    assert "x-password" not in rec.requests[0].headers
    assert (client.ftp_port, client.tcp_port, client.timeout) == (8021, 6464, 1.5)


def test_run_fleet_is_ordered_and_isolates_failures():
    entries = [DeviceEntry(n, f"{n}.lan") for n in ("zulu", "alpha", "mike", "bravo", "kilo")]

    def operation(entry):
        if entry.name == "mike":
            raise DeviceUnreachableError("mike.lan: no answer")
        if entry.name == "bravo":
            raise AuthenticationError("bravo.lan: wrong password")
        if entry.name == "kilo":
            raise DeviceSkipped("already up to date")
        return {"host": entry.host}

    runs = [
        run_fleet(order, operation, concurrency=c)
        for order in (entries, entries[::-1])
        for c in (1, 4)
    ]
    assert all(run == runs[0] for run in runs)
    results = {r.device: r for r in runs[0]}
    assert list(results) == ["alpha", "bravo", "kilo", "mike", "zulu"]
    assert [r.status for r in runs[0]] == ["ok", "failed", "skipped", "failed", "ok"]
    assert results["alpha"].data == {"host": "alpha.lan"} and results["alpha"].exit_code == 0
    assert (results["mike"].error_type, results["mike"].exit_code) == (
        "DeviceUnreachableError",
        ExitCode.UNREACHABLE,
    )
    assert (results["bravo"].error, results["bravo"].exit_code) == (
        "bravo.lan: wrong password",
        ExitCode.AUTH,
    )
    assert (results["kilo"].error, results["kilo"].exit_code, results["kilo"].error_type) == (
        "already up to date",
        0,
        "",
    )


def test_run_fleet_runs_devices_in_parallel():
    barrier = threading.Barrier(2, timeout=10)
    entries = [DeviceEntry("a", "a.lan"), DeviceEntry("b", "b.lan")]
    results = run_fleet(entries, lambda entry: barrier.wait(), concurrency=2)
    assert sorted(r.data for r in results) == [0, 1]


def test_run_fleet_serialises_devices_that_share_a_host():
    overlap = threading.Event()
    active = []

    def operation(entry):
        if active:
            overlap.set()
        active.append(entry.name)
        overlap.wait(0.1)
        active.remove(entry.name)
        return entry.http_port

    entries = [
        DeviceEntry(f"sim{i}", "LocalHost" if i % 2 else "localhost", http_port=i) for i in range(4)
    ]
    results = run_fleet(entries, operation, concurrency=4)
    assert not overlap.is_set()
    assert [r.data for r in results] == [0, 1, 2, 3]


def test_run_fleet_with_nothing_to_do():
    assert run_fleet([], lambda entry: None) == []
