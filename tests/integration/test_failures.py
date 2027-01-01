"""Injected REST failures and how the client classifies them."""

from __future__ import annotations

import pytest

from u2pctl.exceptions import (
    ApiError,
    DeviceTimeoutError,
    DeviceUnreachableError,
    ProtocolError,
    UnsupportedOperationError,
)

HANG_TIMEOUT = 0.3


@pytest.mark.parametrize("retries", [0, 1, 2])
def test_timed_out_get_is_retried_the_configured_number_of_times(
    sim, client_for, monkeypatch, retries
):
    client = client_for(sim, timeout=HANG_TIMEOUT, retries=retries)
    backoff: list[float] = []
    monkeypatch.setattr(client.rest, "_sleep", backoff.append)
    sim.control.fault("http_timeout", match="GET info")
    with pytest.raises(DeviceTimeoutError, match="GET /v1/info timed out"):
        client.info()
    assert sim.state.request_count == 1 + retries
    assert backoff == [0.2, 0.4][:retries]
    assert client.api_version() == "0.1"


def test_get_recovers_when_a_retry_gets_through(sim, client_for, monkeypatch):
    client = client_for(sim, timeout=HANG_TIMEOUT, retries=2)
    monkeypatch.setattr(client.rest, "_sleep", lambda _seconds: None)
    sim.control.fault("http_timeout", match="GET info", count=2)
    assert client.info().firmware_version == "3.14d"
    assert sim.state.request_count == 3


def test_timed_out_mutation_is_attempted_exactly_once(sim, client_for, monkeypatch):
    client = client_for(sim, timeout=HANG_TIMEOUT, retries=2)
    monkeypatch.setattr(client.rest, "_sleep", pytest.fail)
    sim.control.fault("http_timeout", match="PUT machine:reset")
    sim.control.fault("http_timeout", match="POST configs")
    with pytest.raises(DeviceTimeoutError):
        client.machine("reset")
    assert sim.state.request_count == 1
    with pytest.raises(DeviceTimeoutError):
        client.config_apply({"Drive A Settings": {"Drive Bus ID": 10}})
    assert sim.state.request_count == 2
    assert sim.state.events == []
    assert sim.state.current["Drive A Settings"]["Drive Bus ID"] == 8
    client.machine("pause")
    assert sim.state.machine_state == "paused"


def test_powered_off_device_is_unreachable_until_switched_on(sim, client_for, monkeypatch):
    client = client_for(sim, retries=1)
    sleeps: list[float] = []
    monkeypatch.setattr(client.rest, "_sleep", sleeps.append)
    sim.control.power("off")
    with pytest.raises(DeviceUnreachableError) as raised:
        client.info()
    assert not isinstance(raised.value, DeviceTimeoutError)
    assert sleeps == [0.2]
    with pytest.raises(DeviceUnreachableError):
        client.machine("reset")
    sim.control.power("on")
    assert client.info().firmware_version == "3.14d"
    assert [e["event"] for e in sim.state.events] == ["power_off", "power_on"]


def test_stopped_simulator_refuses_connections(make_sim, client_for):
    sim = make_sim()
    client = client_for(sim)
    sim.stop()
    with pytest.raises(DeviceUnreachableError):
        client.info()
    with pytest.raises(DeviceUnreachableError), client.ftp():
        pass
    with pytest.raises(DeviceUnreachableError), client.legacy():
        pass


def test_http_status_fault_becomes_an_api_error(sim, client):
    sim.control.fault("http_status", match="GET drives", status=503, errors=["Busy", "Later"])
    with pytest.raises(ApiError) as raised:
        client.drives()
    assert (raised.value.status, raised.value.errors) == (503, ["Busy", "Later"])
    assert raised.value.operation == "GET /v1/drives"
    assert client.info().firmware_version == "3.14d"


def test_errors_in_a_200_answer_are_not_success(sim, client):
    sim.control.fault("http_app_error", match="PUT machine:pause", errors=["Not now"], count=1)
    with pytest.raises(ApiError, match="Not now") as raised:
        client.machine("pause")
    assert raised.value.status == 200
    assert sim.state.machine_state == "running"
    client.machine("pause")
    assert sim.state.machine_state == "paused"


def test_malformed_json_is_a_protocol_error(sim, client):
    sim.control.fault("http_malformed_json", match="GET configs", count=1)
    with pytest.raises(ProtocolError, match="malformed JSON"):
        client.config_categories()
    assert "Drive A Settings" in client.config_categories()


def test_missing_endpoint_is_unsupported(sim, client):
    sim.control.fault("http_missing_endpoint", match="PUT machine:menu_button")
    sim.control.fault("http_missing_endpoint", match="GET files:info")
    with pytest.raises(UnsupportedOperationError, match="does not provide PUT /v1/machine"):
        client.machine("menu_button")
    with pytest.raises(UnsupportedOperationError):
        client.file_info("/Usb0/x")
    client.machine("reset")
    assert [e["event"] for e in sim.state.events] == ["machine_reset"]


def test_device_that_reboots_after_a_call(sim, client):
    sim.control.fault("reboot_after", count=1)
    client.config_set("Drive A Settings", "Drive Bus ID", 10)
    with pytest.raises(DeviceUnreachableError):
        client.config_category("Drive A Settings")
    sim.control.power("on")
    assert client.config_category("Drive A Settings")["Drive Bus ID"] == 8


def test_faults_are_listed_and_cleared(sim, client):
    sim.control.fault("http_status", match="GET info", status=500)
    assert [f["name"] for f in sim.control.state()["faults"]] == ["http_status"]
    with pytest.raises(ValueError, match="unknown fault"):
        sim.control.fault("gremlins")
    sim.control.clear_faults()
    assert sim.control.state()["faults"] == []
    assert client.info().product == "Ultimate II+"
