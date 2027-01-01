"""The network password on REST, FTP and the command socket."""

from __future__ import annotations

import pytest

from u2pctl.exceptions import AuthenticationError, ProtocolError, UltimateError

PASSWORD = "s3cret pass+word"


@pytest.fixture
def locked(make_sim):
    return make_sim(password=PASSWORD)


def rest_call(client):
    return client.info().firmware_version


def rest_write(client):
    client.config_set("Drive A Settings", "Drive Bus ID", 10)


def ftp_call(client):
    with client.ftp() as ftp:
        return [e.name for e in ftp.listdir("/")]


def tcp_call(client):
    with client.legacy() as legacy:
        return legacy.identify()


CALLS = [rest_call, rest_write, ftp_call, tcp_call]


@pytest.mark.parametrize("call", CALLS)
def test_right_password_is_accepted(locked, client_for, call):
    call(client_for(locked))
    assert locked.state.current["Drive A Settings"]["Drive Bus ID"] == (
        10 if call is rest_write else 8
    )


@pytest.mark.parametrize("call", CALLS)
def test_wrong_password_is_refused(locked, client_for, call):
    with pytest.raises(AuthenticationError) as raised:
        call(client_for(locked, password="not-the-one"))
    assert PASSWORD not in str(raised.value) and "not-the-one" not in str(raised.value)
    assert locked.state.current["Drive A Settings"]["Drive Bus ID"] == 8


@pytest.mark.parametrize("call", [rest_call, rest_write, ftp_call])
def test_missing_password_is_refused(locked, client_for, call):
    with pytest.raises(AuthenticationError):
        call(client_for(locked, password=None))
    assert locked.state.current["Drive A Settings"]["Drive Bus ID"] == 8


def test_command_socket_without_password_is_disconnected(locked, client_for):
    with pytest.raises(ProtocolError, match="closed by the device"):
        tcp_call(client_for(locked, password=None))
    with client_for(locked).legacy() as legacy:
        assert legacy.identify() == locked.state.menu_header()
    assert [e for e in locked.state.events if e.get("via") == "tcp"] == []


def test_password_on_an_open_device_is_harmless(sim, client_for):
    client = client_for(sim, password="unneeded")
    assert rest_call(client) == "3.14d"
    assert ftp_call(client) == ["Flash", "Temp", "Usb0"]
    assert tcp_call(client) == sim.state.menu_header()


def test_password_set_at_runtime_locks_out_the_session_that_set_it(sim, client, client_for):
    client.config_set("Network Settings", "Network Password", PASSWORD)
    with pytest.raises(AuthenticationError):
        client.info()
    assert rest_call(client_for(sim, password=PASSWORD)) == "3.14d"
    sim.control.power("cycle")
    assert rest_call(client) == "3.14d"


def test_authentication_error_is_not_retried(locked, client_for):
    client = client_for(locked, password="not-the-one", retries=2)
    before = locked.state.request_count
    with pytest.raises(UltimateError):
        client.info()
    assert locked.state.request_count == before + 1
