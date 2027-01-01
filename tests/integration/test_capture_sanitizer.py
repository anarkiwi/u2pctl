"""The sanitizer of ``tests/hardware/capture.py``, and a capture taken from a simulator."""

from __future__ import annotations

import copy
import json

import pytest

from hardware.capture import capture, ident_reply, main, sanitize

PASSWORD = "hunter2-Pa55"
LEAKS = ("Kitchen-C64", "C0FFEE", "02:15:41:C0:FF:EE", PASSWORD, "192.168.2.64", "127.0.0.1")

DOCUMENT = {
    "info": {
        "product": "Ultimate II+",
        "firmware_version": "3.14d",
        "hostname": "Kitchen-C64",
        "unique_id": "C0FFEE",
        "ethernet_mac": "02:15:41:C0:FF:EE",
        "errors": [],
    },
    "Network Settings": {
        "Host Name": "Kitchen-C64",
        "Unique ID": "Default",
        "Network Password": PASSWORD,
        "Time Server 1": "pool.ntp.org",
        "SNTP Enable": "Enabled",
    },
    "details": {
        "Network Password": {"current": PASSWORD, "default": ""},
        "Host Name": {"current": "Kitchen-C64", "default": "Ultimate-II"},
        "Drive Bus ID": {"current": 8, "min": 8, "max": 11},
    },
    "WiFi settings": {"Pass phrase": "correct horse", "API Key": 12345, "SSID": "home"},
    "Ethernet Settings": {"Static IP": "192.168.2.64", "Use DHCP": "Enabled"},
    "free text": [
        "hello from Kitchen-C64 (C0FFEE) at 10.0.0.7, mac 02-15-41-c0-ff-ee",
        "firmware 3.14d, core 1.49, 4 drives",
    ],
}


def test_identifiers_and_secrets_are_replaced():
    clean = sanitize(DOCUMENT)
    assert clean["info"] == {
        "product": "Ultimate II+",
        "firmware_version": "3.14d",
        "hostname": "<hostname>",
        "unique_id": "<unique-id>",
        "ethernet_mac": "<mac>",
        "errors": [],
    }
    assert clean["Network Settings"] == {
        "Host Name": "<hostname>",
        "Unique ID": "<unique-id>",
        "Network Password": "<redacted>",
        "Time Server 1": "pool.ntp.org",
        "SNTP Enable": "Enabled",
    }
    assert clean["details"] == {
        "Network Password": {"current": "<redacted>", "default": ""},
        "Host Name": {"current": "<hostname>", "default": "<hostname>"},
        "Drive Bus ID": {"current": 8, "min": 8, "max": 11},
    }
    assert clean["WiFi settings"] == {
        "Pass phrase": "<redacted>",
        "API Key": "<redacted>",
        "SSID": "home",
    }
    assert clean["Ethernet Settings"] == {"Static IP": "<ip>", "Use DHCP": "Enabled"}
    assert clean["free text"] == [
        "hello from <hostname> (<unique-id>) at <ip>, mac <mac>",
        "firmware 3.14d, core 1.49, 4 drives",
    ]
    text = json.dumps(clean)
    assert not any(leak in text for leak in LEAKS)


def test_sanitizing_is_pure_and_idempotent():
    original = copy.deepcopy(DOCUMENT)
    clean = sanitize(DOCUMENT)
    assert original == DOCUMENT
    assert sanitize(clean) == clean


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("3.14d", "3.14d"),
        ("1.2.3", "1.2.3"),
        ("v3.16-6-ga7c16e895", "v3.16-6-ga7c16e895"),
        ("1.2.3.4.5", "1.2.3.4.5"),
        ("gateway 192.168.1.1/24", "gateway <ip>/24"),
        ("AA:BB:CC:DD:EE:FF", "<mac>"),
        ("aa:bb:cc:dd:ee", "aa:bb:cc:dd:ee"),
        ("", ""),
    ],
)
def test_pattern_boundaries(value, expected):
    assert sanitize({"note": value}) == {"note": expected}


def test_short_identities_are_not_scrubbed_from_other_text():
    clean = sanitize({"hostname": "u2", "unique_id": "", "product": "u2 cartridge"})
    assert clean == {"hostname": "<hostname>", "unique_id": "", "product": "u2 cartridge"}


def test_extra_pairs_and_keys():
    clean = sanitize(
        {"seen at my-nas.local": ["my-nas.local:80"]}, extra=[("my-nas.local", "<host>")]
    )
    assert clean == {"seen at <host>": ["<host>:80"]}


@pytest.fixture
def protected(make_sim):
    return make_sim(model="u64e", firmware="3.16", password=PASSWORD, unique_id="C0FFEE")


def test_capture_from_a_simulator_is_complete_and_clean(protected, client_for):
    document = capture(client_for(protected), discovery_port=protected.ports["discovery_port"])
    responses = document["responses"]
    assert set(responses) == {
        "/v1/version",
        "/v1/info",
        "/v1/configs",
        "/v1/drives",
        "udp ident",
        *(f"/v1/configs/{category}" for category in protected.state.catalogue),
    }
    assert responses["/v1/version"] == {"version": "0.1", "errors": []}
    assert responses["/v1/info"]["product"] == "Ultimate 64 Elite"
    assert responses["/v1/info"]["unique_id"] == "<unique-id>"
    assert responses["/v1/info"]["ethernet_mac"] == "<mac>"
    network = responses["/v1/configs/Network Settings"]["Network Settings"]
    assert (network["Network Password"], network["Host Name"]) == ("<redacted>", "<hostname>")
    assert responses["/v1/configs/Drive A Settings"]["Drive A Settings"]["Drive Bus ID"] == 8
    assert responses["udp ident"]["your_string"] == "<token>"
    assert responses["udp ident"]["password_protected"] is True
    text = json.dumps(document)
    for leak in (
        PASSWORD,
        "C0FFEE",
        protected.state.hostname,
        protected.state.ethernet_mac,
        "127.0.0.1",
    ):
        assert leak not in text
    assert protected.state.events == []


def test_capture_records_failures_instead_of_stopping(protected, client_for):
    protected.control.fault("udp_silent")
    protected.control.fault("http_status", match="GET drives", status=500, errors=["boom"])
    document = capture(
        client_for(protected), discovery_port=protected.ports["discovery_port"], timeout=0.2
    )
    assert document["responses"]["udp ident"] is None
    assert document["responses"]["/v1/drives"]["capture_error"].startswith("ApiError")
    assert document["responses"]["/v1/info"]["firmware_version"] == "3.16"


def test_ident_reply_ignores_answers_it_cannot_use(protected):
    port = protected.ports["discovery_port"]
    assert ident_reply("127.0.0.1", port, 1.0)["firmware_version"] == "3.16"
    protected.control.fault("udp_truncated")
    assert ident_reply("127.0.0.1", port, 1.0) is None


def test_command_line(protected, tmp_path, monkeypatch, capsys):
    ports = protected.ports
    arguments = [
        *("--host", "127.0.0.1", "--http-port", str(ports["http_port"])),
        *("--discovery-port", str(ports["discovery_port"]), "--password-env", "CAPTURE_PASSWORD"),
    ]
    with pytest.raises(SystemExit) as unset:
        main(arguments)
    assert unset.value.code == 2

    monkeypatch.setenv("CAPTURE_PASSWORD", PASSWORD)
    output = tmp_path / "capture.json"
    assert main([*arguments, "--output", str(output)]) == 0
    document = json.loads(output.read_text())
    assert document["format"] == "u2pctl-capture"
    assert document["responses"]["/v1/info"]["hostname"] == "<hostname>"
    assert PASSWORD not in output.read_text()
    progress = capsys.readouterr()
    assert progress.out == "" and "GET /v1/info" in progress.err

    assert main(arguments) == 0
    assert json.loads(capsys.readouterr().out) == document
