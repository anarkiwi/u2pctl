"""UDP ident replies, targets and reply collection."""

from __future__ import annotations

import json
import socket
import threading

import pytest

from u2pctl import discovery
from u2pctl.discovery import Target, discover, parse_reply
from u2pctl.models import Model

WAIT = 0.4


def _reply(token, **fields):
    return json.dumps(
        {"product": "Ultimate II+ 3.16 (11F)", "your_string": token, **fields}
    ).encode()


@pytest.fixture(name="responder")
def responder_fixture():
    """Start UDP responders on loopback; each answers a request with scripted datagrams."""
    stop = threading.Event()
    resources = []

    def start(script):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(0.05)
        requests = []

        def serve():
            while not stop.is_set():
                try:
                    data, peer = sock.recvfrom(4096)
                except TimeoutError:
                    continue
                except OSError:
                    return
                requests.append(data)
                for datagram in script(data[4:].decode()):
                    sock.sendto(datagram, peer)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        resources.append((sock, thread))
        return sock.getsockname()[1], requests

    yield start
    stop.set()
    for sock, thread in resources:
        thread.join(timeout=2)
        sock.close()


def test_parse_reply_reads_every_field():
    data = json.dumps(
        {
            "product": "Ultimate 64 Elite (V1.49) 3.14d",
            "firmware_version": "3.14d",
            "fpga_version": "122",
            "core_version": "1.49",
            "hostname": "Attic",
            "menu_header": "*** Ultimate 64 Elite (V1.49) 3.14d ***",
            "your_string": "tok",
            "unique_id": "D09B96",
            "password_protected": True,
            "added_later": [1, 2],
        }
    ).encode()
    device = parse_reply(data, "10.0.0.9", 64, "tok")
    assert (device.address, device.port) == ("10.0.0.9", 64)
    assert (device.model, device.firmware_version, device.core_version) == (
        Model.U64E,
        "3.14d",
        "1.49",
    )
    assert (device.hostname, device.unique_id, device.fpga_version) == ("Attic", "D09B96", "122")
    assert device.password_protected is True and device.identity == "D09B96"


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_parse_reply_tolerates_missing_optional_fields(flag):
    fields = {} if flag is None else {"password_protected": flag}
    device = parse_reply(json.dumps({"your_string": "t", **fields}).encode(), "10.0.0.9", 6464, "t")
    assert (device.product, device.unique_id, device.hostname) == ("", "", "")
    assert device.password_protected is False
    assert device.model is Model.UNKNOWN and device.identity == "10.0.0.9:6464"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_reply("other"), "different token"),
        (json.dumps({"product": "Ultimate II+"}).encode(), "different token"),
        (b'["your_string", "t"]', "not a JSON object"),
        (b"t,Ultimate-IIp,*** Ultimate II+ 3.14d (11F) ***", None),
        (b'{"your_string": "t"', None),
        (b'{"your_string": "\xff\xfe"}', None),
        (b"", None),
    ],
)
def test_parse_reply_rejects(data, message):
    with pytest.raises(ValueError, match=message):
        parse_reply(data, "10.0.0.9", 64, "t")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ultimate.lan", Target("ultimate.lan", 64)),
        ("192.168.1.64:6464", Target("192.168.1.64", 6464)),
        ("[fe80::1]:70", Target("fe80::1", 70)),
        ("[fe80::1]", Target("fe80::1", 64)),
        ("fe80::1", Target("fe80::1", 64)),
        ("host:port", Target("host:port", 64)),
    ],
)
def test_target_parse(text, expected):
    assert Target.parse(text) == expected


def test_target_parse_default_port():
    assert Target.parse("sim.local", 6400) == Target("sim.local", 6400)
    assert Target.parse("sim.local:1", 6400).port == 1


def test_discover_collects_devices_and_reports_duplicates_and_malformed(responder):
    def first(token):
        return [
            _reply(token, hostname="zulu", unique_id="AAAAAA"),
            _reply(token, hostname="zulu", unique_id="AAAAAA"),
            b"\xff not json",
            _reply("stale-token", hostname="ghost"),
            _reply(token, hostname="alpha", unique_id="BBBBBB", password_protected=True),
        ]

    port_one, requests = responder(first)
    port_two, _ = responder(lambda token: [_reply(token, hostname="mike")])
    result = discover([Target("127.0.0.1", port_one), Target("127.0.0.1", port_two)], timeout=WAIT)
    assert [d.hostname for d in result.devices] == ["alpha", "mike", "zulu"]
    assert [d.port for d in result.devices] == [port_one, port_two, port_one]
    assert result.devices[0].password_protected and result.devices[0].model is Model.U2P
    assert result.duplicates == 1
    assert len(result.malformed) == 2
    assert all(m.startswith(f"127.0.0.1:{port_one}: ") for m in result.malformed)
    assert any("different token" in m for m in result.malformed)
    assert not result.send_errors
    (request,) = requests
    assert request[:4] == b"json" and 0 < len(request[4:]) <= discovery.TOKEN_LIMIT


def test_discover_uses_a_fresh_token_each_time(responder):
    port, requests = responder(lambda token: [_reply(token)])
    for _ in range(2):
        assert len(discover([Target("127.0.0.1", port)], timeout=WAIT).devices) == 1
    assert requests[0] != requests[1]


def test_devices_without_unique_id_are_told_apart_by_address(responder):
    port_one, _ = responder(lambda token: [_reply(token), _reply(token)])
    port_two, _ = responder(lambda token: [_reply(token)])
    result = discover([Target("127.0.0.1", port_one), Target("127.0.0.1", port_two)], timeout=WAIT)
    assert sorted(d.port for d in result.devices) == sorted([port_one, port_two])
    assert result.duplicates == 1


def test_discover_with_a_silent_target(responder):
    port, requests = responder(lambda token: [])
    result = discover([Target("127.0.0.1", port)], timeout=0.2)
    assert (result.devices, result.malformed, result.duplicates) == ([], [], 0)
    assert len(requests) == 1


def test_discover_records_send_errors():
    result = discover([Target("127.0.0.1", 0)], timeout=0.05)
    assert not result.devices
    assert len(result.send_errors) == 1 and result.send_errors[0].startswith("127.0.0.1:0: ")


@pytest.mark.parametrize("interfaces", [["127.0.0.1"], None])
def test_broadcast_goes_out_of_each_interface(responder, monkeypatch, interfaces):
    monkeypatch.setattr(discovery, "BROADCAST_ADDRESS", "127.0.0.1")
    monkeypatch.setattr(discovery, "local_ipv4_addresses", lambda: [])
    port, requests = responder(lambda token: [_reply(token, unique_id="C0FFEE")])
    result = discover(timeout=WAIT, interfaces=interfaces, port=port)
    assert [d.unique_id for d in result.devices] == ["C0FFEE"]
    assert len(requests) == 1


def test_unusable_interface_is_reported_and_does_not_wait(monkeypatch):
    monkeypatch.setattr(discovery, "BROADCAST_ADDRESS", "127.0.0.1")
    result = discover(timeout=30.0, interfaces=["203.0.113.77"], port=9)
    assert not result.devices
    assert len(result.send_errors) == 1 and result.send_errors[0].startswith("203.0.113.77: ")


def test_local_ipv4_addresses_excludes_loopback(monkeypatch):
    def addresses(host, port, family):
        assert family == socket.AF_INET
        return [(family, 0, 0, "", (a, 0)) for a in ("127.0.0.1", "198.51.100.7", "0.0.0.0")]

    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    found = discovery.local_ipv4_addresses()
    assert "198.51.100.7" in found
    assert not any(a.startswith("127.") or a == "0.0.0.0" for a in found)
    assert found == sorted(found)


def test_local_ipv4_addresses_survives_resolver_failure(monkeypatch):
    def broken(*args):
        raise OSError("no resolver")

    monkeypatch.setattr(socket, "getaddrinfo", broken)
    assert "198.51.100.7" not in discovery.local_ipv4_addresses()


def test_no_reply_hints_name_the_ways_out():
    text = " ".join(discovery.NO_REPLY_HINTS)
    assert "--target" in text and "3.11" in text
