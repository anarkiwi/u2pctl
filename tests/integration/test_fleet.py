"""One operation across several simulated devices."""

from __future__ import annotations

import pytest

from u2pctl.exceptions import ConfigurationError, ExitCode
from u2pctl.fleet import DeviceSkipped, FleetConfig, run_fleet

FIRMWARE = {"alpha": "3.16", "bravo": "3.14d", "charlie": "3.11"}


@pytest.fixture
def fleet(make_sim):
    return {
        name: make_sim(name=name, firmware=firmware, unique_id=f"{index:06X}")
        for index, (name, firmware) in enumerate(FIRMWARE.items(), 1)
    }


def firmware_of(entry) -> str:
    with entry.client(2.0, retries=0) as client:
        return client.info().firmware_version


@pytest.mark.parametrize("concurrency", [1, 3])
def test_every_device_answers(fleet, entry_for, concurrency):
    entries = [entry_for(fleet[name]) for name in ("charlie", "alpha", "bravo")]
    results = run_fleet(entries, firmware_of, concurrency=concurrency)
    assert [(r.device, r.status, r.data) for r in results] == [
        (name, "ok", firmware) for name, firmware in FIRMWARE.items()
    ]
    assert all(r.exit_code == 0 and r.error == "" for r in results)


def test_one_device_down_does_not_stop_the_others(fleet, entry_for):
    fleet["bravo"].control.power("off")
    entries = [entry_for(fleet[name]) for name in ("charlie", "bravo", "alpha")]
    results = run_fleet(entries, firmware_of)
    assert [(r.device, r.status) for r in results] == [
        ("alpha", "ok"),
        ("bravo", "failed"),
        ("charlie", "ok"),
    ]
    failed = results[1]
    assert failed.error_type == "DeviceUnreachableError"
    assert failed.exit_code == ExitCode.UNREACHABLE
    assert failed.data is None and "GET /v1/info" in failed.error
    assert [r.data for r in results] == ["3.16", None, "3.11"]


def test_skips_and_distinct_failures(fleet, make_sim, entry_for):
    locked = make_sim(name="delta", password="s3cret", unique_id="DDDDDD")
    entries = [entry_for(sim) for sim in fleet.values()] + [entry_for(locked, password="nope")]

    def operation(entry):
        version = firmware_of(entry)
        if version == "3.16":
            raise DeviceSkipped("already current")
        return version

    results = run_fleet(entries, operation)
    assert [(r.device, r.status, r.exit_code) for r in results] == [
        ("alpha", "skipped", 0),
        ("bravo", "ok", 0),
        ("charlie", "ok", 0),
        ("delta", "failed", ExitCode.AUTH),
    ]
    assert results[0].error == "already current"
    assert "nope" not in results[3].error and "nope" not in repr(entries[3])


def test_configuration_file_round_trip(fleet, fleet_config, monkeypatch):
    path = fleet_config(
        *fleet.values(),
        password_env={"bravo": "BRAVO_PASSWORD"},
        overrides={"charlie": {"unique_id": "000003"}},
    )
    config = FleetConfig.load(path)
    assert sorted(config.devices) == sorted(FIRMWARE)
    assert config.devices["alpha"].http_port == fleet["alpha"].ports["http_port"]
    assert [e.name for e in config.select(all_devices=True)] == sorted(FIRMWARE)
    assert config.find("000003").name == "charlie"
    assert [e.name for e in config.select(devices=["charlie", "alpha"])] == ["alpha", "charlie"]
    with pytest.raises(ConfigurationError, match="matches several devices"):
        config.find("127.0.0.1")
    with pytest.raises(ConfigurationError, match="no target"):
        config.select()
    with pytest.raises(ConfigurationError, match="BRAVO_PASSWORD is not set"):
        config.devices["bravo"].resolve_password()
    monkeypatch.setenv("BRAVO_PASSWORD", "from-env")
    assert config.devices["bravo"].resolve_password() == "from-env"

    results = run_fleet(
        config.select(all_devices=True), firmware_of, concurrency=config.concurrency
    )
    assert [r.data for r in results] == list(FIRMWARE.values())
    config.save()
    assert FleetConfig.load(path).devices == config.devices
