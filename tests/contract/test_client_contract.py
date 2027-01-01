"""The client against independently derived protocol facts."""

from __future__ import annotations

import ftplib
import json
from urllib.parse import parse_qsl, unquote

import httpx
import pytest

from u2pctl.client import UltimateClient
from u2pctl.discovery import IDENT_PORT, TOKEN_LIMIT, parse_reply
from u2pctl.exceptions import AuthenticationError
from u2pctl.models import DriveInfo, Model
from u2pctl.transports import tcp
from u2pctl.transports.ftp import FtpTransport, parse_list_line

NOT_REST = {"close", "ftp", "legacy"}


def _upload(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"\x01\x08data")
    return path


CALLS = {
    "api_version": [lambda c, t: c.api_version()],
    "info": [lambda c, t: c.info()],
    "config_categories": [lambda c, t: c.config_categories()],
    "config_category": [lambda c, t: c.config_category("Drive A Settings")],
    "config_details": [lambda c, t: c.config_details("Drive A Settings")],
    "config_all": [lambda c, t: c.config_all()],
    "config_apply": [lambda c, t: c.config_apply({"Drive A Settings": {"Drive Bus ID": 9}})],
    "config_set": [lambda c, t: c.config_set("Drive A Settings", "Drive Type", "1581")],
    "config_save_to_flash": [lambda c, t: c.config_save_to_flash()],
    "config_load_from_flash": [lambda c, t: c.config_load_from_flash()],
    "config_reset_to_default": [lambda c, t: c.config_reset_to_default()],
    "drives": [lambda c, t: c.drives()],
    "drive_mount": [
        lambda c, t: c.drive_mount("a", "/Usb0/my disks/a+b.d64"),
        lambda c, t: c.drive_mount("b", "/Usb0/x.g64", image_type="g64", mode="readonly"),
    ],
    "drive_mount_upload": [
        lambda c, t: c.drive_mount_upload("a", _upload(t, "x.d64")),
        lambda c, t: c.drive_mount_upload(
            "a", _upload(t, "x.d81"), image_type="d81", mode="unlinked"
        ),
    ],
    "drive_command": [
        (lambda c, t, command=command: c.drive_command("a", command))
        for command in ("reset", "remove", "unlink", "on", "off")
    ],
    "drive_set_mode": [
        (lambda c, t, mode=mode: c.drive_set_mode("b", mode)) for mode in ("1541", "1571", "1581")
    ],
    "drive_load_rom": [lambda c, t: c.drive_load_rom("a", "/Flash/roms/1541 fast.rom")],
    "machine": [
        (lambda c, t, command=command: c.machine(command))
        for command in ("reset", "reboot", "pause", "resume", "poweroff", "menu_button")
    ],
    "read_memory": [lambda c, t: c.read_memory(0xD020, 2), lambda c, t: c.read_memory(0)],
    "write_memory": [
        lambda c, t: c.write_memory(0x0400, b"\x01\x02"),
        lambda c, t: c.write_memory(0x0400, bytes(300)),
    ],
    "run": [
        (lambda c, t, name=name: c.run(f"/Usb0/demo{name}"))
        for name in (".prg", ".crt", ".sid", ".mod")
    ]
    + [
        lambda c, t: c.run("/Usb0/demo.prg", load_only=True),
        lambda c, t: c.run("/Usb0/tune.sid", song=3),
    ],
    "run_upload": [
        (lambda c, t, name=name: c.run_upload(_upload(t, f"demo{name}")))
        for name in (".prg", ".crt", ".sid", ".mod")
    ]
    + [
        lambda c, t: c.run_upload(_upload(t, "demo.prg"), load_only=True),
        lambda c, t: c.run_upload(_upload(t, "tune.sid"), song=3),
    ],
    "file_info": [lambda c, t: c.file_info("/Usb0/dir with space/a:b?.d64")],
    "create_disk_image": [
        lambda c, t: c.create_disk_image("/Usb0/new.d64"),
        lambda c, t: c.create_disk_image("/Usb0/new.d64", tracks=40, diskname="WORK DISK"),
        lambda c, t: c.create_disk_image("/Usb0/new.d71", diskname="A"),
        lambda c, t: c.create_disk_image("/Usb0/new.d81"),
        lambda c, t: c.create_disk_image("/Usb0/new.dnp", tracks=10),
    ],
}


@pytest.fixture(name="recording_client")
def recording_client_fixture(fixture):
    requests: list[httpx.Request] = []
    info = fixture("info_u64")["body"]
    categories = fixture("configs_categories")["body"]

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.raw_path.decode().partition("?")[0]
        if path == "/v1/info":
            return httpx.Response(200, json=info)
        if path == "/v1/configs" and request.method == "GET":
            return httpx.Response(200, json=categories)
        if path.startswith("/v1/configs/") and request.method == "GET":
            category = unquote(path.split("/")[3])
            return httpx.Response(200, json={category: {}, "errors": []})
        if path.endswith(":readmem"):
            return httpx.Response(
                200, content=b"\x00", headers={"content-type": "application/octet-stream"}
            )
        return httpx.Response(200, json={"errors": []})

    with UltimateClient("device.test", http_transport=httpx.MockTransport(respond)) as client:
        yield client, requests


def test_call_table_covers_every_rest_method_of_the_client():
    public = {
        name
        for name, member in vars(UltimateClient).items()
        if callable(member) and not name.startswith("_")
    }
    assert public - NOT_REST == set(CALLS)


@pytest.mark.parametrize(
    ("method", "index"),
    [(name, index) for name, calls in CALLS.items() for index in range(len(calls))],
)
def test_client_requests_exist_upstream(method, index, recording_client, templates, tmp_path):
    client, requests = recording_client
    CALLS[method][index](client, tmp_path)
    assert requests, "the method made no request"
    for request in requests:
        path, _, query = request.url.raw_path.decode().partition("?")
        candidates = templates.match(request.method, path)
        assert candidates, f"{request.method} {path} is not an upstream operation"
        sent = {name for name, _ in parse_qsl(query, keep_blank_values=True)}
        assert any(
            {q["name"] for q in op["query"] if q["required"]}
            <= sent
            <= {q["name"] for q in op["query"]}
            for op in candidates
        ), f"{request.method} {path} sent query parameters {sorted(sent)}"


def _serving(fixture_data):
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.decode() == fixture_data["request"]["target"]
        assert request.method == fixture_data["request"]["method"]
        return httpx.Response(fixture_data["status"], json=fixture_data["body"])

    return UltimateClient("device.test", http_transport=httpx.MockTransport(respond))


def test_client_parses_version(fixture):
    with _serving(fixture("version")) as client:
        assert client.api_version() == "0.1"


@pytest.mark.parametrize("name", ["info_u2p", "info_u64"])
def test_client_parses_info(fixture, name):
    data = fixture(name)
    with _serving(data) as client:
        info = client.info()
    body, expect = data["body"], data["expect"]
    assert info.model is Model(expect["model"])
    assert str(info.version) == expect["version"]
    assert info.core_version == expect["core_version"]
    for key in ("product", "firmware_version", "fpga_version", "hostname", "unique_id"):
        assert getattr(info, key) == body[key]
    for key in ("git_commit_hash", "ethernet_mac", "wifi_mac"):
        assert getattr(info, key) == body.get(key, "")


def test_client_parses_config_fixtures(fixture):
    with _serving(fixture("configs_categories")) as client:
        assert client.config_categories() == fixture("configs_categories")["body"]["categories"]
    values = fixture("configs_category")
    with _serving(values) as client:
        assert client.config_category("Drive A Settings") == values["body"]["Drive A Settings"]
    detail = fixture("configs_item")
    with _serving(detail) as client:
        details = client.config_details("Drive A Settings")
    assert details == detail["body"]["Drive A Settings"]
    assert details["Drive Bus ID"]["max"] == 11
    assert details["Drive Type"]["values"][-1] == "1581"


def test_client_parses_drives(fixture):
    with _serving(fixture("drives")) as client:
        drives = client.drives()
    assert [d.name for d in drives] == ["a", "b", "softiec"]
    assert drives[0] == DriveInfo(
        name="a",
        enabled=True,
        bus_id=8,
        type="1541",
        rom="1541.rom",
        image_file="work.d64",
        image_path="/Usb0/disks",
    )
    assert drives[2].partitions == [{"id": 0, "path": "/Temp/"}]
    assert drives[2].last_error.startswith("73,")
    assert drives[2].rom == ""


def test_client_maps_forbidden_to_authentication_error(fixture):
    with _serving(fixture("forbidden")) as client, pytest.raises(AuthenticationError):
        client.api_version()


def test_client_parses_ident_reply(fixture):
    data = fixture("ident_json")
    assert data["port"] == IDENT_PORT and data["token_limit"] == TOKEN_LIMIT
    token = data["request"][4:][: data["token_limit"]]
    device = parse_reply(json.dumps(data["reply"]).encode(), "192.0.2.7", data["port"], token)
    reply = data["reply"]
    assert device.model is Model.U2P
    assert device.password_protected is True
    assert (device.unique_id, device.identity) == (reply["unique_id"], reply["unique_id"])
    for key in ("product", "firmware_version", "fpga_version", "hostname", "menu_header"):
        assert getattr(device, key) == reply[key]
    assert device.core_version == ""


def test_client_parses_list_lines(fixture):
    for sample in fixture("ftp_listing")["list"]:
        entry = parse_list_line(sample["line"] + "\r\n")
        assert (entry.name, entry.is_dir, entry.size) == (
            sample["name"],
            sample["is_dir"],
            sample["size"],
        )


@pytest.mark.parametrize("style", ["mlsd", "list"])
def test_ftp_transport_reads_both_listing_styles(fixture, style, monkeypatch):
    data = fixture("ftp_listing")
    features = data["features"] if style == "mlsd" else ["SIZE"]
    commands: list[str] = []

    class ScriptedFtp(ftplib.FTP):
        def connect(self, *args, **kwargs):
            return "220"

        def login(self, *args, **kwargs):
            return "230"

        def quit(self):
            return "221"

        def sendcmd(self, cmd):
            return "211-Features:\n " + "\n ".join(features) + "\n211 End"

        def retrlines(self, cmd, callback=None):
            commands.append(cmd)
            for sample in data[style]:
                callback(sample["line"])
            return "226"

    monkeypatch.setattr(ftplib, "FTP", ScriptedFtp)
    with FtpTransport("device.test") as ftp:
        entries = ftp.listdir("/Usb0")
    assert commands[0].startswith("MLSD" if style == "mlsd" else "LIST")
    expected = sorted(data[style], key=lambda s: s["name"])
    assert [(e.name, e.is_dir, e.size) for e in entries] == [
        (s["name"], s["is_dir"], s["size"]) for s in expected
    ]
    if style == "mlsd":
        assert [e.modified for e in entries] == [s["modified"] for s in expected]


def test_tcp_frames_match_the_documented_layout(fixture):
    data = fixture("tcp_framing")
    assert data["port"] == UltimateClient("device.test").tcp_port
    offered = {
        f"SOCKET_{name}": value
        for name, value in vars(tcp).items()
        if name.startswith("CMD_") and isinstance(value, int)
    }
    assert offered == {frame["name"]: int(frame["code"], 16) for frame in data["frames"]}
    for frame in data["frames"]:
        payload = bytes.fromhex(frame["payload_fill"]) * frame["payload_length"]
        encoded = tcp.encode_command(int(frame["code"], 16), payload)
        assert encoded == bytes.fromhex(frame["header"]) + payload, frame["name"]
