"""The exact requests each UltimateClient method sends."""

from __future__ import annotations

import json

import httpx
import pytest

from u2pctl.client import MAX_WRITEMEM_URL_BYTES, UltimateClient, drive_name
from u2pctl.exceptions import ApiError, ConfigurationError, UnsupportedOperationError
from u2pctl.models import DriveInfo, Model

DRIVE_A = "/v1/configs/Drive%20A%20Settings"


def _local(tmp_path, name, data=b"\x01\x08payload"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _only_info(rec):
    return [line for line in rec.lines if line != "GET /v1/info"]


def test_version_and_info(recorder, info_of):
    rec = recorder({"GET /v1/version": {"version": "0.1"}, "GET /v1/info": info_of["u2p"]})
    client = rec.client()
    assert client.api_version() == "0.1"
    assert client.info().model is Model.U2P
    assert client.info().hostname == "Ultimate-IIp-A1B2C3"
    assert client.info(cached=True).unique_id == "A1B2C3"
    assert rec.lines == ["GET /v1/version", "GET /v1/info", "GET /v1/info"]


def test_cached_info_is_fetched_once_when_missing(recorder, info_of):
    rec = recorder({"GET /v1/info": info_of["u64"]})
    client = rec.client()
    assert client.info(cached=True).model is Model.U64
    client.info(cached=True)
    assert rec.lines == ["GET /v1/info"]


def test_api_version_defaults_to_empty(recorder):
    assert recorder().client().api_version() == ""


def test_config_reads_use_exact_names(recorder):
    rec = recorder(
        {
            "GET /v1/configs": {"categories": ["Drive A Settings", "Network Settings"]},
            f"GET {DRIVE_A}": {"Drive A Settings": {"Drive Bus ID": 8}},
            f"GET {DRIVE_A}/%2A": {"Drive A Settings": {"Drive Bus ID": {"current": 8, "min": 8}}},
            "GET /v1/configs/Network%20Settings": {"Network Settings": {"Host Name": "x"}},
        }
    )
    client = rec.client()
    assert client.config_categories() == ["Drive A Settings", "Network Settings"]
    assert client.config_category("Drive A Settings") == {"Drive Bus ID": 8}
    assert client.config_details("Drive A Settings") == {"Drive Bus ID": {"current": 8, "min": 8}}
    del rec.requests[:]
    assert client.config_all() == {
        "Drive A Settings": {"Drive Bus ID": 8},
        "Network Settings": {"Host Name": "x"},
    }
    assert rec.lines == ["GET /v1/configs", f"GET {DRIVE_A}", "GET /v1/configs/Network%20Settings"]


@pytest.mark.parametrize(
    ("asked", "line", "answer", "expected"),
    [
        (
            "drive a settings",
            "GET /v1/configs/drive%20a%20settings",
            {"Drive A Settings Extra": {"n": 1}, "Drive A Settings": {"Drive": "Enabled"}},
            {"Drive": "Enabled"},
        ),
        ("Drive*", "GET /v1/configs/Drive%2A", {"Drive A Settings": {"Drive": "Enabled"}}, None),
        ("Tape", "GET /v1/configs/Tape", {}, None),
        ("errors", "GET /v1/configs/errors", {}, None),
        ("Odd", "GET /v1/configs/Odd", {"Odd": "not an object"}, None),
        ("A/B: 100%", "GET /v1/configs/A%2FB%3A%20100%25", {"A/B: 100%": {}}, {}),
    ],
)
def test_config_category_keeps_only_the_exact_match(recorder, asked, line, answer, expected):
    rec = recorder({line: answer})
    client = rec.client()
    if expected is None:
        with pytest.raises(ApiError, match="no configuration category named") as caught:
            client.config_category(asked)
        assert caught.value.status == 404
    else:
        assert client.config_category(asked) == expected
    assert rec.lines == [line]


def test_config_apply_posts_one_body_per_category_and_collects_errors(recorder, reply):
    answers = iter(
        [
            reply({"errors": ["bad item", "bad value"]}, 400),
            httpx.Response(500, text="boom"),
            reply(),
        ]
    )
    rec = recorder(lambda request: next(answers))
    errors = rec.client().config_apply(
        {
            "Drive A Settings": {"Drive Bus ID": 9, "Drive": "Enabled"},
            "Empty": {},
            "Broken": {"x": 1},
            "Network Settings": {"Host Name": "den"},
        }
    )
    assert errors == ["bad item", "bad value", "POST /v1/configs: HTTP 500"]
    assert rec.lines == ["POST /v1/configs"] * 3
    assert [json.loads(r.content) for r in rec.requests] == [
        {"Drive A Settings": {"Drive Bus ID": 9, "Drive": "Enabled"}},
        {"Broken": {"x": 1}},
        {"Network Settings": {"Host Name": "den"}},
    ]
    assert all(r.headers["content-type"] == "application/json" for r in rec.requests)


def test_config_set(recorder, reply):
    rec = recorder()
    rec.client().config_set("Drive A Settings", "Drive Bus ID", 10)
    assert json.loads(rec.requests[0].content) == {"Drive A Settings": {"Drive Bus ID": 10}}
    refusing = recorder({"POST /v1/configs": reply({"errors": ["out of range"]}, 400)})
    with pytest.raises(ApiError, match="set Drive A Settings/Drive Bus ID: out of range"):
        refusing.client().config_set("Drive A Settings", "Drive Bus ID", 99)


def test_config_flash_commands(recorder):
    rec = recorder({"PUT /v1/configs:save_to_flash": {"written": ["Drive A Settings"]}})
    client = rec.client()
    assert client.config_save_to_flash() == ["Drive A Settings"]
    client.config_load_from_flash()
    client.config_reset_to_default()
    assert rec.lines == [
        "PUT /v1/configs:save_to_flash",
        "PUT /v1/configs:load_from_flash",
        "PUT /v1/configs:reset_to_default",
    ]
    assert all(r.content == b"" for r in rec.requests)
    assert recorder().client().config_save_to_flash() == []


def test_drives(recorder):
    rec = recorder(
        {
            "GET /v1/drives": {
                "drives": [
                    {"a": {"enabled": True, "bus_id": 8, "type": "1541", "image_file": "x.d64"}},
                    {"softiec": {"enabled": False, "bus_id": 11, "partitions": [{"id": 0}]}},
                ]
            }
        }
    )
    assert rec.client().drives() == [
        DriveInfo("a", True, 8, type="1541", image_file="x.d64"),
        DriveInfo("softiec", False, 11, partitions=[{"id": 0}]),
    ]
    assert recorder().client().drives() == []


@pytest.mark.parametrize(
    ("kwargs", "query"),
    [
        ({}, "image=%2FUsb0%2Fmy%20disks%2Fa%2Bb.d64"),
        (
            {"image_type": "g64", "mode": "readonly"},
            "image=%2FUsb0%2Fmy%20disks%2Fa%2Bb.d64&type=g64&mode=readonly",
        ),
        ({"mode": "unlinked"}, "image=%2FUsb0%2Fmy%20disks%2Fa%2Bb.d64&mode=unlinked"),
    ],
)
def test_drive_mount(recorder, kwargs, query):
    rec = recorder()
    rec.client().drive_mount("A", "/Usb0/my disks/a+b.d64", **kwargs)
    assert rec.lines == [f"PUT /v1/drives/a:mount?{query}"]


def test_drive_mount_upload(recorder, tmp_path):
    rec = recorder()
    rec.client().drive_mount_upload("b", _local(tmp_path, "my disk.d81"), image_type="d81")
    assert rec.lines == ["POST /v1/drives/b:mount?type=d81"]
    assert b'filename="my disk.d81"' in rec.requests[0].content
    assert b"\x01\x08payload" in rec.requests[0].content
    assert set(rec.requests[0].extensions["timeout"].values()) == {30.0}


@pytest.mark.parametrize(
    "call",
    [
        lambda c, p: c.drive_mount("c", "/x.d64"),
        lambda c, p: c.drive_mount("a", "/x.d64", image_type="dnp"),
        lambda c, p: c.drive_mount("a", "/x.d64", mode="rw"),
        lambda c, p: c.drive_mount_upload("a", p, image_type="zip"),
        lambda c, p: c.drive_command("a", "explode"),
        lambda c, p: c.drive_command("", "reset"),
        lambda c, p: c.drive_set_mode("a", "1551"),
        lambda c, p: c.drive_load_rom("d", "/x.rom"),
        lambda c, p: c.machine("selfdestruct"),
        lambda c, p: c.read_memory(-1, 1),
        lambda c, p: c.read_memory(0x10000, 1),
        lambda c, p: c.read_memory(0xFFFF, 2),
        lambda c, p: c.read_memory(0, 0),
        lambda c, p: c.write_memory(0xFFFF, b"ab"),
        lambda c, p: c.write_memory(0x1000, b""),
        lambda c, p: c.run("/Usb0/readme.txt"),
        lambda c, p: c.run("/Usb0/noextension"),
        lambda c, p: c.run("/Usb0/tune.sid", load_only=True),
        lambda c, p: c.run_upload(p),
        lambda c, p: c.create_disk_image("/Usb0/x.prg"),
        lambda c, p: c.create_disk_image("/Usb0/x"),
        lambda c, p: c.create_disk_image("/Usb0/x.dnp"),
    ],
)
def test_invalid_arguments_are_refused_before_any_request(recorder, tmp_path, call):
    rec = recorder()
    with pytest.raises(ConfigurationError):
        call(rec.client(), _local(tmp_path, "image.bin"))
    assert rec.lines == []


@pytest.mark.parametrize("command", ["reset", "remove", "unlink", "on", "off"])
def test_drive_command(recorder, command):
    rec = recorder()
    rec.client().drive_command("B", command)
    assert rec.lines == [f"PUT /v1/drives/b:{command}"]


def test_drive_name():
    assert [drive_name(n) for n in ("A", "b", "SoftIEC")] == ["a", "b", "softiec"]
    with pytest.raises(ConfigurationError, match="unknown drive 'z'"):
        drive_name("z")


@pytest.mark.parametrize(
    ("model", "mode", "lines"),
    [
        ("u2", "1541", ["PUT /v1/drives/a:set_mode?mode=1541"]),
        ("u2p", "1571", ["GET /v1/info", "PUT /v1/drives/a:set_mode?mode=1571"]),
        ("u64", "1581", ["GET /v1/info", "PUT /v1/drives/a:set_mode?mode=1581"]),
        ("u2", "1571", None),
        ("u2", "1581", None),
    ],
)
def test_drive_set_mode(recorder, info_of, model, mode, lines):
    rec = recorder({"GET /v1/info": info_of[model]})
    client = rec.client()
    if lines is None:
        with pytest.raises(UnsupportedOperationError, match="multi_drive_modes"):
            client.drive_set_mode("a", mode)
        assert rec.lines == ["GET /v1/info"]
    else:
        client.drive_set_mode("a", mode)
        assert rec.lines == lines


def test_drive_load_rom(recorder):
    rec = recorder()
    rec.client().drive_load_rom("a", "/Flash/roms/jiffy dos.rom")
    assert rec.lines == ["PUT /v1/drives/a:load_rom?file=%2FFlash%2Froms%2Fjiffy%20dos.rom"]


@pytest.mark.parametrize("command", ["reset", "reboot", "pause", "resume", "menu_button"])
def test_machine(recorder, command):
    rec = recorder()
    rec.client().machine(command)
    assert rec.lines == [f"PUT /v1/machine:{command}"]


@pytest.mark.parametrize(("model", "allowed"), [("u2p", False), ("u2", False), ("u64", True)])
def test_poweroff_needs_an_ultimate_64(recorder, info_of, model, allowed):
    rec = recorder({"GET /v1/info": info_of[model]})
    client = rec.client()
    if allowed:
        client.machine("poweroff")
    else:
        with pytest.raises(UnsupportedOperationError, match="poweroff is not available"):
            client.machine("poweroff")
    assert _only_info(rec) == (["PUT /v1/machine:poweroff"] if allowed else [])


def test_poweroff_is_attempted_when_the_model_is_unknown(recorder, reply):
    rec = recorder(
        {
            "GET /v1/info": {"product": "Something New", "firmware_version": "4.0"},
            "PUT /v1/machine:poweroff": reply({"errors": ["not supported"]}, 501),
        }
    )
    with pytest.raises(UnsupportedOperationError, match="not supported"):
        rec.client().machine("poweroff")
    assert rec.lines == ["GET /v1/info", "PUT /v1/machine:poweroff"]


@pytest.mark.parametrize(
    ("address", "length", "query"),
    [
        (0xD020, 2, "address=D020&length=2"),
        (0, 65536, "address=0000&length=65536"),
        (0xFFFF, 1, "address=FFFF&length=1"),
        (0x2B, None, "address=002B&length=256"),
    ],
)
def test_read_memory(recorder, address, length, query):
    body = httpx.Response(
        200, content=b"\x0e\x06", headers={"content-type": "application/octet-stream"}
    )
    rec = recorder(lambda request: body)
    args = (address,) if length is None else (address, length)
    assert rec.client().read_memory(*args) == b"\x0e\x06"
    assert rec.lines == [f"GET /v1/machine:readmem?{query}"]


def test_write_memory_switches_to_upload_above_the_url_limit(recorder):
    rec = recorder()
    client = rec.client()
    small = bytes(range(MAX_WRITEMEM_URL_BYTES))
    client.write_memory(0x0400, b"\x00\xab\xff")
    client.write_memory(0xC000, small)
    client.write_memory(0xC000, small + b"\x80")
    assert rec.lines == [
        "PUT /v1/machine:writemem?address=0400&data=00ABFF",
        f"PUT /v1/machine:writemem?address=C000&data={small.hex().upper()}",
        "POST /v1/machine:writemem?address=C000",
    ]
    assert rec.requests[1].content == b""
    assert small + b"\x80" in rec.requests[2].content
    assert rec.requests[2].headers["content-type"].startswith("multipart/form-data")


@pytest.mark.parametrize(
    ("name", "kwargs", "runner", "query"),
    [
        ("demo.prg", {}, "run_prg", ""),
        ("DEMO.PRG", {}, "run_prg", ""),
        ("demo.prg", {"load_only": True}, "load_prg", ""),
        ("demo.prg", {"song": 2}, "run_prg", ""),
        ("game.crt", {}, "run_crt", ""),
        ("tune.sid", {}, "sidplay", ""),
        ("tune.sid", {"song": 3}, "sidplay", "songnr=3"),
        ("tune.sid", {"song": 0}, "sidplay", "songnr=0"),
        ("track.mod", {}, "modplay", ""),
    ],
)
def test_run_and_run_upload_choose_the_runner_by_extension(
    recorder, tmp_path, name, kwargs, runner, query
):
    rec = recorder()
    client = rec.client()
    assert client.run(f"/Usb0/my files/{name}", **kwargs) == runner
    assert client.run_upload(_local(tmp_path, name), **kwargs) == runner
    remote = f"file=%2FUsb0%2Fmy%20files%2F{name}" + (f"&{query}" if query else "")
    assert rec.lines == [
        f"PUT /v1/runners:{runner}?{remote}",
        f"POST /v1/runners:{runner}" + (f"?{query}" if query else ""),
    ]
    assert f'filename="{name}"'.encode() in rec.requests[1].content


def test_file_info(recorder):
    rec = recorder(
        {
            "GET /v1/files/%2FUsb0%2Fa%20b%3F.d64:info": {
                "files": {"size": 174848, "extension": "D64"}
            }
        }
    )
    assert rec.client().file_info("/Usb0/a b?.d64") == {"size": 174848, "extension": "D64"}
    assert recorder().client().file_info("/x") == {}


@pytest.mark.parametrize(
    ("path", "kwargs", "line"),
    [
        ("/Usb0/new.d64", {}, "PUT /v1/files/%2FUsb0%2Fnew.d64:create_d64"),
        (
            "/Usb0/new.D64",
            {"tracks": 40, "diskname": "WORK DISK"},
            "PUT /v1/files/%2FUsb0%2Fnew.D64:create_d64?tracks=40&diskname=WORK%20DISK",
        ),
        (
            "/Usb0/new.d71",
            {"tracks": 70, "diskname": "A"},
            "PUT /v1/files/%2FUsb0%2Fnew.d71:create_d71?diskname=A",
        ),
        ("/Usb0/new.d81", {"tracks": 80}, "PUT /v1/files/%2FUsb0%2Fnew.d81:create_d81"),
        ("/Usb0/hd.dnp", {"tracks": 255}, "PUT /v1/files/%2FUsb0%2Fhd.dnp:create_dnp?tracks=255"),
    ],
)
def test_create_disk_image(recorder, path, kwargs, line):
    rec = recorder()
    rec.client().create_disk_image(path, **kwargs)
    assert rec.lines == [line]


def test_other_transports_inherit_the_connection_settings(recorder):
    client = UltimateClient(
        "device.test",
        password="s3cret",
        ftp_port=2121,
        tcp_port=6464,
        timeout=3.0,
        http_transport=recorder().transport,
    )
    ftp, legacy = client.ftp(), client.legacy()
    assert (ftp.host, ftp.port, legacy.host, legacy.port) == (
        "device.test",
        2121,
        "device.test",
        6464,
    )
    assert "s3cret" not in repr(client) + repr(client.rest)
    assert repr(client) == "UltimateClient(host='device.test')"


def test_password_is_sent_with_every_request(recorder):
    rec = recorder()
    with rec.client(password="s3cret") as client:
        client.api_version()
        client.machine("reset")
    assert [r.headers["x-password"] for r in rec.requests] == ["s3cret", "s3cret"]
    with pytest.raises(RuntimeError):
        client.api_version()
