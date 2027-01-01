"""The simulated REST API, update images and device state."""

from __future__ import annotations

import json
import re

import pytest

from u2pctl.simulator import images, rest
from u2pctl.simulator.state import DeviceState, Fault

DRIVE_A = "/v1/configs/Drive%20A%20Settings"
BUS_ID = f"{DRIVE_A}/Drive%20Bus%20ID"
JSON = {"Content-Type": "application/json"}


@pytest.fixture(name="state")
def state_fixture(tmp_path):
    state = DeviceState(tmp_path / "device")
    (state.root / "Usb0" / "my disks").mkdir()
    (state.root / "Usb0" / "my disks" / "a+b.d64").write_bytes(bytes(174848))
    (state.root / "Usb0" / "demo.prg").write_bytes(b"\x01\x08demo")
    return state


def call(state, method, target, body=b"", headers=None):
    response = rest.handle(state, method, target, headers or {}, body)
    data = json.loads(response.body) if response.content_type == "application/json" else None
    return response.status, data


def errors(state, method, target, body=b"", headers=None):
    status, data = call(state, method, target, body, headers)
    return status, data["errors"]


def bus_id(state):
    return state.current["Drive A Settings"]["Drive Bus ID"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Drive+A%20Settings", "Drive A Settings"),
        ("a%2Bb%2fc%3A", "a+b/c:"),
        ("100%", "100%"),
        ("%zz%4", "%zz%4"),
        ("%C3%A9", "é"),
    ],
)
def test_url_decode(text, expected):
    assert rest.url_decode(text) == expected


@pytest.mark.parametrize(
    ("pattern", "name", "matches"),
    [
        ("drive*", "Drive A Settings", True),
        ("*BUS*", "Drive Bus ID", True),
        ("Drive ? Settings", "Drive B Settings", True),
        ("Drive", "Drive A Settings", False),
        ("a.c", "abc", False),
        ("*", "", True),
    ],
)
def test_pattern_match(pattern, name, matches):
    assert rest.pattern_match(pattern, name) is matches


def test_target_is_cut_before_it_is_decoded():
    parsed = rest.parse_target(
        "PUT", "/v1/files/%2FUsb0%2Fa%3Ab/c+d:create_d64?diskname=x%26y+z&tracks", {}, b""
    )
    assert (parsed.route, parsed.command) == ("files", "create_d64")
    assert parsed.path == ["/Usb0/a:b", "c d"]
    assert parsed.args == {"diskname": "x&y z", "tracks": ""}
    assert parsed.full_path == "/Usb0/a:b/c d" and parsed.name == "PUT files:create_d64"
    bare = rest.parse_target("GET", "v1/version", {}, b"")
    assert (bare.route, bare.command, bare.path, bare.args) == ("version", "none", [], {})


@pytest.mark.parametrize(
    ("method", "target"),
    [
        ("GET", "/v1/nope"),
        ("GET", "/v2/version"),
        ("GET", "/v1"),
        ("GET", "/"),
        ("GET", "/v1/machine:explode"),
        ("POST", "/v1/version"),
        ("DELETE", "/v1/configs"),
        ("GET", "/v1/Version"),
    ],
)
@pytest.mark.parametrize("password", ["", "s3cret"])
def test_unknown_route_is_a_bare_404(tmp_path, method, target, password):
    state = DeviceState(tmp_path, password=password)
    response = rest.handle(state, method, target, {}, b"")
    assert (response.status, response.body, response.content_type) == (404, b"", "")
    assert state.request_count == 1


def test_password_is_checked_before_arguments(tmp_path):
    state = DeviceState(tmp_path, password="s3cret")
    assert errors(state, "PUT", "/v1/drives/a:mount?bogus=1") == (403, ["Forbidden."])
    assert errors(state, "GET", "/v1/version", headers={"X-PASSWORD": "S3CRET"}) == (
        403,
        ["Forbidden."],
    )
    assert call(state, "GET", "/v1/version", headers={"x-PassWord": "s3cret"})[0] == 200
    state.current["Network Settings"]["Network Password"] = ""
    assert call(state, "GET", "/v1/version", headers={"X-Password": "anything"})[0] == 200


@pytest.mark.parametrize(
    ("method", "target", "expected"),
    [
        ("PUT", "/v1/drives/a:mount", ["Function mount requires parameter image"]),
        (
            "PUT",
            "/v1/drives/a:mount?bogus=1&type=d64",
            [
                "Function mount does not have parameter bogus",
                "Function mount requires parameter image",
            ],
        ),
        ("GET", "/v1/version?x=1", ["Function none does not have parameter x"]),
        ("PUT", "/v1/machine:writemem?address=0400", ["Function writemem requires parameter data"]),
        (
            "PUT",
            "/v1/files/Usb0/x.dnp:create_dnp",
            ["Function create_dnp requires parameter tracks"],
        ),
        (
            "PUT",
            "/v1/files/Usb0/x.d81:create_d81?tracks=80",
            ["Function create_d81 does not have parameter tracks"],
        ),
    ],
)
def test_parameter_validation(state, method, target, expected):
    assert errors(state, method, target) == (400, expected)


@pytest.mark.parametrize(
    "target",
    ["/v1/configs", "/v1/drives/a:mount", "/v1/runners:run_prg", "/v1/machine:writemem?address=0"],
)
def test_post_without_body(state, target):
    assert errors(state, "POST", target) == (412, ["Expected Body, but got none."])


def test_config_get_levels_and_wildcards(state):
    _, listing = call(state, "GET", "/v1/configs")
    assert listing["categories"] == list(state.catalogue) and listing["errors"] == []
    _, both = call(state, "GET", "/v1/configs/drive*")
    assert list(both) == ["Drive A Settings", "Drive B Settings", "errors"]
    assert both["Drive B Settings"]["Drive Bus ID"] == 9
    _, plus = call(state, "GET", "/v1/configs/Drive+A+Settings")
    assert plus == {"Drive A Settings": state.current["Drive A Settings"], "errors": []}
    _, detail = call(state, "GET", "/v1/configs/drive%20a*/*bus*")
    assert detail == {
        "Drive A Settings": {
            "Drive Bus ID": {"current": 8, "min": 8, "max": 11, "format": "%d", "default": 8}
        },
        "errors": [],
    }
    _, enum = call(state, "GET", f"{DRIVE_A}/Drive%20Type")
    assert enum["Drive A Settings"]["Drive Type"] == {
        "current": "1541",
        "values": ["1541", "1571", "1581"],
        "default": "1541",
    }
    _, nothing = call(state, "GET", f"{DRIVE_A}/nothing")
    assert nothing == {"Drive A Settings": {}, "errors": []}


@pytest.mark.parametrize(("firmware", "status"), [("3.14d", 200), ("3.16", 404)])
def test_config_get_without_a_matching_category(tmp_path, firmware, status):
    state = DeviceState(tmp_path, firmware=firmware)
    got, data = call(state, "GET", "/v1/configs/Tape*")
    assert got == status and list(data) == ["errors"]
    assert bool(data["errors"]) == (status == 404)


@pytest.mark.parametrize(
    ("target", "status", "value"),
    [
        (f"{BUS_ID}?value=10", 200, 10),
        (f"{BUS_ID}/11", 200, 11),
        ("/v1/configs/drive%20a*/*bus*/9", 200, 9),
        (f"{BUS_ID}?value=0x0A", 200, 10),
        (f"{BUS_ID}?value=12", 400, 8),
        (f"{BUS_ID}?value=ten", 400, 8),
        (f"{BUS_ID}", 400, 8),
        (f"{BUS_ID}/9?value=10", 400, 8),
        (f"{DRIVE_A}?value=10", 400, 8),
        ("/v1/configs/Nope/Drive%20Bus%20ID?value=10", 404, 8),
        (f"{DRIVE_A}/Nope?value=10", 404, 8),
    ],
)
def test_config_put(state, target, status, value):
    got, data = call(state, "PUT", target)
    assert got == status and bool(data["errors"]) == (status != 200)
    assert bus_id(state) == value


def test_config_put_value_kinds(state):
    assert call(state, "PUT", f"{DRIVE_A}/Drive%20Type?value=1581")[0] == 200
    assert call(state, "PUT", f"{DRIVE_A}/Drive?value=disabled")[0] == 200
    assert call(state, "PUT", f"{DRIVE_A}/ROM%20for%201541%20mode?value=jiffy+dos%2B.rom")[0] == 200
    assert errors(state, "PUT", f"{DRIVE_A}/Drive%20Type?value=1551") == (
        400,
        ["Value '1551' is not a valid choice for item Drive Type"],
    )
    assert errors(state, "PUT", f"{BUS_ID}?value=99") == (
        400,
        ["Value 99 is outside of the allowable range (8-11)"],
    )
    current = state.current["Drive A Settings"]
    assert (current["Drive Type"], current["Drive"]) == ("1581", "Disabled")
    assert current["ROM for 1541 mode"] == "jiffy dos+.rom"


def test_config_post_applies_good_items_and_reports_bad_ones(state):
    body = {
        "Drive A Settings": {
            "Drive Bus ID": 10,
            "Drive Type": "1571",
            "Nope": 1,
            "Drive": True,
            "Extra RAM": None,
            "Disk swap delay": [1],
            "Freezes in menu": 1.5,
            "Resets when C64 resets": "maybe",
        },
        "drive b settings": {"Drive Bus ID": 10},
        "Drive B Settings": 5,
        "Network Settings": {"Host Name": "attic"},
    }
    status, found = errors(state, "POST", "/v1/configs", json.dumps(body).encode(), JSON)
    assert status == 400
    assert found == [
        "'Nope' is not a valid item name in category 'Drive A Settings'.",
        "Value given for 'Drive' cannot be of type boolean.",
        "Value given for 'Extra RAM' should be a string or an integer.",
        "Value given for 'Disk swap delay' should be a literal.",
        "Value given for 'Freezes in menu' should be a string or an integer.",
        "Value 'maybe' is not a valid choice for item Resets when C64 resets",
        "'drive b settings' is not a valid configuration category name.",
        "Element 'Drive B Settings' should be an object.",
    ]
    current = state.current
    assert (bus_id(state), current["Drive A Settings"]["Drive Type"]) == (10, "1571")
    assert current["Drive A Settings"]["Drive"] == "Enabled"
    assert current["Drive B Settings"]["Drive Bus ID"] == 9
    assert state.hostname == "attic"


def test_config_post_success_and_string_numbers(state):
    body = json.dumps({"Drive A Settings": {"Drive Bus ID": "11", "Drive": "disabled"}}).encode()
    assert call(state, "POST", "/v1/configs", body, JSON) == (200, {"errors": []})
    assert (bus_id(state), state.current["Drive A Settings"]["Drive"]) == (11, "Disabled")


@pytest.mark.parametrize(
    ("body", "headers", "status", "message"),
    [
        (b"{}", {}, 400, "Content type should be 'application/json'."),
        (b"{}", {"Content-Type": "text/plain"}, 400, "Content type should be 'application/json'."),
        (b"{not json", JSON, 400, "JSON content could not be parsed. Error: -1"),
        (b"[1]", JSON, 400, "Root is not an object."),
        (
            b'{"a": "' + b"x" * rest.MAX_CONFIG_BODY + b'"}',
            JSON,
            500,
            "Could not buffer attachment.",
        ),
    ],
)
def test_config_post_rejects(state, body, headers, status, message):
    assert errors(state, "POST", "/v1/configs", body, headers) == (status, [message])


def test_flash_save_load_and_reset(state):
    call(state, "PUT", f"{BUS_ID}?value=10")
    call(state, "PUT", "/v1/configs/Drive%20B%20Settings/Drive%20Bus%20ID?value=11")
    assert state.stale_categories() == ["Drive A Settings", "Drive B Settings"]
    assert call(state, "PUT", "/v1/configs/Drive%20A*:save_to_flash") == (
        200,
        {"written": ["Drive A Settings"], "errors": []},
    )
    assert state.stale_categories() == ["Drive B Settings"]
    assert call(state, "PUT", "/v1/configs:save_to_flash")[1]["written"] == ["Drive B Settings"]
    assert call(state, "PUT", "/v1/configs:save_to_flash")[1]["written"] == []

    call(state, "PUT", f"{BUS_ID}?value=9")
    assert call(state, "PUT", "/v1/configs:load_from_flash") == (200, {"errors": []})
    assert bus_id(state) == 10
    assert call(state, "PUT", "/v1/configs/Drive%20A%20Settings:reset_to_default")[1] == {
        "reset": ["Drive A Settings"],
        "errors": [],
    }
    assert bus_id(state) == 8 and state.flash["Drive A Settings"]["Drive Bus ID"] == 10
    assert state.current["Drive B Settings"]["Drive Bus ID"] == 11
    assert call(state, "PUT", "/v1/configs/Drive*:load_from_flash")[1]["loaded"] == [
        "Drive A Settings",
        "Drive B Settings",
    ]
    assert bus_id(state) == 10
    assert errors(state, "PUT", "/v1/configs/a/b:save_to_flash") == (400, ["Path depth exceeds 1."])


@pytest.mark.parametrize(("save", "survives"), [(False, False), (True, True)])
def test_power_cycle_keeps_only_what_flash_holds(state, save, survives):
    call(state, "PUT", f"{BUS_ID}?value=10")
    call(state, "PUT", "/v1/drives/a:mount?image=%2FUsb0%2Fmy+disks%2Fa%2Bb.d64")
    call(state, "PUT", "/v1/machine:pause")
    if save:
        call(state, "PUT", "/v1/configs:save_to_flash")
    state.power_off()
    assert state.powered is False
    state.power_on()
    assert bus_id(state) == (10 if survives else 8)
    assert state.drives["a"].image_file == "" and state.machine_state == "running"
    assert [e["event"] for e in state.events][-2:] == ["power_off", "power_on"]


def test_drive_mount_and_listing(state):
    status, data = call(
        state, "PUT", "/v1/drives/a:mount?image=%2FUsb0%2Fmy+disks%2Fa%2Bb.d64&mode=readonly"
    )
    assert (status, data["file"], data["Ftype"]) == (200, "a+b.d64", 0)
    _, listing = call(state, "GET", "/v1/drives")
    drive = listing["drives"][0]["a"]
    assert (drive["image_file"], drive["image_path"]) == ("a+b.d64", "/Usb0/my disks")
    assert state.events[-1] == {
        "event": "mount",
        "drive": "a",
        "image": "/Usb0/my disks/a+b.d64",
        "type": "d64",
        "mode": "readonly",
    }
    assert call(state, "PUT", "/v1/drives/a:remove")[0] == 200
    assert state.drives["a"].image_file == ""


@pytest.mark.parametrize(
    ("target", "status", "message"),
    [
        ("/v1/drives/a:mount?image=%2FUsb0%2Fmissing.d64", 404, "Cannot open file"),
        ("/v1/drives/a:mount?image=%2F..%2F..%2Fetc%2Fpasswd", 404, "Cannot open file"),
        ("/v1/drives/c:mount?image=%2FUsb0%2Fmissing.d64", 400, "Invalid Drive 'c'"),
        ("/v1/drives/c:mount?image=%2FUsb0%2Fdemo.prg", 400, "Invalid Drive 'c'"),
        ("/v1/drives/a:mount?image=%2FUsb0%2Fdemo.prg", 400, "Invalid Type 'prg'"),
        ("/v1/drives/a:mount?image=%2FUsb0%2Fdemo.prg&type=d64&mode=rw", 400, "Invalid Type 'd64'"),
        ("/v1/drives:reset", 400, "Invalid Drive ''"),
        ("/v1/drives/softiec:reset", 405, "SubSystem does not implement command executer"),
        ("/v1/drives/a:set_mode?mode=1551", 400, "Invalid Drive Type '1551'"),
        ("/v1/drives/a:load_rom?file=%2FUsb0%2Fmissing.rom", 404, "Cannot open file"),
        ("/v1/drives/a:load_rom?file=%2FUsb0%2Fdemo.prg", 412, "Drive ROM is invalid"),
    ],
)
def test_drive_errors(state, target, status, message):
    assert errors(state, "PUT", target) == (status, [message])


def test_drive_commands_change_state(state):
    (state.root / "Flash" / "fast.rom").write_bytes(bytes(16384))
    assert call(state, "PUT", "/v1/drives/b:on")[0] == 200 and state.drives["b"].enabled
    assert call(state, "PUT", "/v1/drives/b:off")[0] == 200 and not state.drives["b"].enabled
    assert call(state, "PUT", "/v1/drives/a:load_rom?file=%2FFlash%2Ffast.rom")[0] == 200
    assert call(state, "GET", "/v1/drives")[1]["drives"][0]["a"]["rom"] == "fast.rom"
    assert call(state, "PUT", "/v1/drives/a:set_mode?mode=1581") == (
        200,
        {"mode": "1581", "errors": []},
    )
    drive = call(state, "GET", "/v1/drives")[1]["drives"][0]["a"]
    assert (drive["type"], drive["rom"]) == ("1581", "1581.rom")
    assert [e["event"] for e in state.events] == ["drive_on", "drive_off"]


def test_original_cartridge_has_only_1541_mode(tmp_path):
    state = DeviceState(tmp_path, model="u2")
    assert call(state, "PUT", "/v1/drives/a:set_mode?mode=1541")[0] == 200
    status, data = call(state, "PUT", "/v1/drives/a:set_mode?mode=1571")
    assert (status, data) == (405, {"mode": "1571", "errors": ["This hardware only supports 1541"]})
    assert state.drives["a"].mode == "1541"


@pytest.mark.parametrize(
    ("headers", "body", "name"),
    [
        ({"Content-Disposition": 'attachment; filename="raw disk.d64"'}, bytes(16), "raw disk.d64"),
        ({}, bytes(16), "upload.bin"),
        (
            {"Content-Type": "multipart/form-data; boundary=XX"},
            b'--XX\r\nContent-Disposition: form-data; name="file"; filename="form.d64"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n" + bytes(16) + b"\r\n--XX--\r\n",
            "form.d64",
        ),
    ],
)
def test_upload_mount(state, headers, body, name):
    status, data = call(state, "POST", "/v1/drives/a:mount?type=d64", body, headers)
    assert (status, data["file"]) == (200, name)
    assert (state.root / "Temp" / name).read_bytes() == bytes(16)
    assert (state.drives["a"].image_file, state.drives["a"].image_path) == (name, "/Temp")


def test_upload_without_a_file_part(state):
    headers = {"Content-Type": "multipart/form-data; boundary=XX"}
    assert errors(state, "POST", "/v1/drives/a:mount", b"--XX--\r\n", headers) == (
        400,
        ["Upload of file failed."],
    )
    assert errors(state, "POST", "/v1/runners:run_prg", b"--XX--\r\n", headers) == (
        400,
        ["Upload of file failed."],
    )
    assert errors(state, "POST", "/v1/machine:writemem?address=C000", b"--XX--\r\n", headers) == (
        404,
        ["Could not read data from attachment"],
    )


@pytest.mark.parametrize(
    ("model", "status"), [("u2p", 501), ("u2", 501), ("u64", 200), ("u64e2", 200)]
)
def test_poweroff(tmp_path, model, status):
    state = DeviceState(tmp_path, model=model)
    assert call(state, "PUT", "/v1/machine:poweroff")[0] == status
    assert state.powered is (status != 200)


def test_machine_commands(state):
    assert call(state, "PUT", "/v1/machine:pause")[0] == 200 and state.machine_state == "paused"
    assert call(state, "PUT", "/v1/machine:resume")[0] == 200 and state.machine_state == "running"
    for command in ("reset", "reboot", "menu_button"):
        assert call(state, "PUT", f"/v1/machine:{command}") == (200, {"errors": []})
    assert [e["event"] for e in state.events] == [
        "machine_pause",
        "machine_resume",
        "machine_reset",
        "machine_reboot",
        "machine_menu_button",
    ]
    assert state.powered


def test_memory_round_trip(state):
    assert call(state, "PUT", "/v1/machine:writemem?address=D020&data=0e06") == (
        200,
        {"address": "D020", "length": 2, "errors": []},
    )
    response = rest.handle(state, "GET", "/v1/machine:readmem?address=d01f&length=4", {}, b"")
    assert (response.status, response.content_type) == (200, "application/octet-stream")
    assert response.body == b"\x00\x0e\x06\x00"
    assert "attachment" in response.headers["Content-Disposition"]
    assert len(rest.handle(state, "GET", "/v1/machine:readmem?address=0", {}, b"").body) == 256
    headers = {"Content-Disposition": 'attachment; filename="memory.bin"'}
    assert call(state, "POST", "/v1/machine:writemem?address=FFFE", b"\xaa\xbb", headers)[0] == 200
    assert bytes(state.memory[-2:]) == b"\xaa\xbb"


@pytest.mark.parametrize(
    ("method", "target", "body", "message"),
    [
        ("GET", "/v1/machine:readmem?address=ZZ", b"", "Invalid address"),
        ("GET", "/v1/machine:readmem?address=10000", b"", "Invalid address"),
        ("GET", "/v1/machine:readmem?address=0&length=0", b"", "Invalid length"),
        (
            "GET",
            "/v1/machine:readmem?address=FFFF&length=2",
            b"",
            "Memory read exceeds location $FFFF",
        ),
        ("PUT", "/v1/machine:writemem?address=xyz&data=00", b"", "Invalid address"),
        (
            "PUT",
            "/v1/machine:writemem?address=0400&data=0g",
            b"",
            "Invalid char '?' at position 0.",
        ),
        (
            "PUT",
            "/v1/machine:writemem?address=0400&data=",
            b"",
            "Use this API call to write at least one byte!",
        ),
        (
            "PUT",
            "/v1/machine:writemem?address=FFFF&data=0102",
            b"",
            "Memory write exceeds location $FFFF",
        ),
        (
            "PUT",
            "/v1/machine:writemem?address=0400&data=" + "00" * 129,
            b"",
            "Maximum length of 128 bytes exceeded. Consider using POST method with attachment.",
        ),
        ("POST", "/v1/machine:writemem?address=-1", b"x", "Invalid address"),
        ("POST", "/v1/machine:writemem?address=FFFF", b"xy", "Memory write exceeds location $FFFF"),
    ],
)
def test_memory_errors(state, method, target, body, message):
    assert errors(state, method, target, body) == (400, [message])
    assert not any(state.memory)


@pytest.mark.parametrize("runner", ["run_prg", "load_prg", "run_crt", "sidplay", "modplay"])
def test_runners(state, runner):
    assert call(state, "PUT", f"/v1/runners:{runner}?file=%2FUsb0%2Fdemo.prg") == (
        200,
        {"errors": []},
    )
    assert state.events[-1] == {"event": runner, "file": "/Usb0/demo.prg", "size": 6}
    assert errors(state, "PUT", f"/v1/runners:{runner}?file=%2FUsb0%2Fmissing") == (
        404,
        ["Cannot open file"],
    )
    headers = {"Content-Disposition": 'attachment; filename="up.bin"'}
    assert call(state, "POST", f"/v1/runners:{runner}", b"12345", headers)[0] == 200
    assert state.events[-1] == {"event": runner, "file": "up.bin", "size": 5, "uploaded": True}
    songnr = call(state, "PUT", f"/v1/runners:{runner}?file=%2FUsb0%2Fdemo.prg&songnr=2")[0]
    assert songnr == (200 if runner == "sidplay" else 400)


def test_file_info(state):
    assert call(state, "GET", "/v1/files/%2FUsb0%2Fmy%20disks%2Fa%2Bb.d64:info") == (
        200,
        {
            "files": {
                "path": "/Usb0/my disks/a+b.d64",
                "filename": "a+b.d64",
                "size": 174848,
                "extension": "D64",
            },
            "errors": [],
        },
    )
    assert call(state, "GET", "/v1/files/Usb0/my+disks:info")[1]["files"]["size"] == 0
    assert errors(state, "GET", "/v1/files/Usb0/missing.d64:info") == (404, ["FILE DOESN'T EXIST"])
    assert errors(state, "GET", "/v1/files/..%2F..%2Fetc%2Fpasswd:info")[0] == 404


@pytest.mark.parametrize(
    ("target", "size", "diskname"),
    [
        ("/v1/files/Usb0/new.d64:create_d64", 174848, "new"),
        (
            "/v1/files/%2FUsb0%2Fnew.d64:create_d64?tracks=40&diskname=WORK+DISK",
            196608,
            "WORK DISK",
        ),
        ("/v1/files/Usb0/new.d71:create_d71", 349696, "new"),
        ("/v1/files/Usb0/new.d81:create_d81?diskname=x", 819200, "x"),
        ("/v1/files/Usb0/new.dnp:create_dnp?tracks=3", 196608, "new"),
    ],
)
def test_create_disk_image(state, target, size, diskname):
    status, data = call(state, "PUT", target)
    assert (status, data["bytes_written"], data["diskname"]) == (200, size, diskname)
    created = state.root / "Usb0" / re.search(r"new\.\w+", target)[0]
    assert created.stat().st_size == size


@pytest.mark.parametrize(
    ("target", "status", "message"),
    [
        (
            "/v1/files/Usb0/x.d64:create_d64?tracks=34",
            400,
            "Track count should be between 35 and 41.",
        ),
        (
            "/v1/files/Usb0/x.d64:create_d64?tracks=42",
            400,
            "Track count should be between 35 and 41.",
        ),
        (
            "/v1/files/Usb0/x.d64:create_d64?tracks=many",
            400,
            "Track count should be between 35 and 41.",
        ),
        ("/v1/files/Usb0/x.dnp:create_dnp?tracks=0", 400, "Invalid number of tracks (1-255)."),
        ("/v1/files/Usb0/x.dnp:create_dnp?tracks=256", 400, "Invalid number of tracks (1-255)."),
        ("/v1/files/Usb0/no/such/x.d64:create_d64", 500, "PATH DOESN'T EXIST"),
        ("/v1/files/x.d64:create_d64", 500, "PATH DOESN'T EXIST"),
    ],
)
def test_create_disk_image_errors(state, target, status, message):
    assert errors(state, "PUT", target) == (status, [message])
    assert not list(state.root.rglob("x.*"))


def test_injected_faults(state):
    state.faults = [
        Fault("http_missing_endpoint", match="GET version", count=1),
        Fault("http_status", match="GET info", count=2, params={"status": 503, "errors": ["busy"]}),
        Fault("http_app_error", match="GET drives", count=1),
        Fault("http_malformed_json", match="GET configs", count=1),
        Fault("http_timeout", match="PUT machine:reset", count=1),
        Fault("config_reject", match="Drive A Settings/Drive Bus ID"),
    ]
    assert rest.handle(state, "GET", "/v1/version", {}, b"").status == 404
    assert call(state, "GET", "/v1/version")[0] == 200
    assert [errors(state, "GET", "/v1/info") for _ in range(2)] == [(503, ["busy"])] * 2
    assert call(state, "GET", "/v1/info")[0] == 200
    assert errors(state, "GET", "/v1/drives") == (200, ["Generic Error"])
    malformed = rest.handle(state, "GET", "/v1/configs", {}, b"")
    with pytest.raises(ValueError):
        json.loads(malformed.body)
    hung = rest.handle(state, "PUT", "/v1/machine:reset", {}, b"")
    assert hung.hang and state.events == []
    assert call(state, "PUT", f"{BUS_ID}?value=10")[0] == 400
    assert (
        call(state, "PUT", "/v1/configs/Drive%20B%20Settings/Drive%20Bus%20ID?value=10")[0] == 200
    )
    assert bus_id(state) == 8
    assert [f.name for f in state.faults] == ["config_reject"]


def test_reboot_faults_take_the_device_down(state):
    state.faults = [Fault("reboot_after", count=1)]
    assert call(state, "PUT", f"{BUS_ID}?value=10")[0] == 200
    assert state.powered is False
    state.power_on()
    assert bus_id(state) == 8 and state.faults == []


@pytest.mark.parametrize(
    ("family", "version"), [(None, "3.16"), ("Ultimate_NiosII", "3.14d"), ("", "3.0beta7")]
)
def test_read_image_round_trip(family, version):
    assert images.read_image(images.build_image(version, family=family)) == (family, version)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "Invalid Update Image"),
        (images.MULTI_TARGET_MAGIC + b"short", "Invalid Update Image"),
        (images.MULTI_TARGET_MAGIC + bytes(32) + b"tiny", "Invalid Update Image"),
        (images.build_image("3.16")[:-1], "Invalid Update Image"),
        (
            images.build_image("3.16")[:8] + bytes(4) + images.build_image("3.16")[12:],
            "Invalid Update Image",
        ),
        (images.build_image("3.16").replace(b"SYNTHETIC", b"GENUINE!!"), "not a synthetic image"),
    ],
)
def test_read_image_rejects(data, message):
    with pytest.raises(ValueError, match=message):
        images.read_image(data)


def test_resolve_never_leaves_the_device_root(state):
    root = state.root.resolve()
    for path in ("/../../etc/passwd", "../..", "/Usb0/../../x", "\\..\\x"):
        assert state.resolve(path).resolve().is_relative_to(root)
    assert state.resolve("b.prg", cwd="/Usb0/dir") == state.root / "Usb0" / "dir" / "b.prg"
    assert state.resolve("/Flash/./x", cwd="/Usb0") == state.root / "Flash" / "x"
    (state.root / "Usb0" / "escape").symlink_to(state.root.parent)
    assert state.resolve("/Usb0/escape/outside") is None


def test_simulated_update_flow(state):
    staged = state.root / "Usb0" / "update.u2p"
    staged.write_bytes(images.build_image("3.16"))
    (state.root / "Usb0" / "other.u64").write_bytes(images.build_image("3.16"))
    (state.root / "Usb0" / "wrong.cfw").write_bytes(images.build_image("3.16", family="U64MK1"))
    (state.root / "Usb0" / "junk.u2p").write_bytes(b"junk")
    assert state.start_update("/Usb0/missing.u2p") == "FILE DOESN'T EXIST"
    assert state.start_update("/Usb0/other.u64") == "Not an update file for this product"
    assert state.start_update("/Usb0/wrong.cfw") == "Wrong Product Family"
    assert state.start_update("/Usb0/junk.u2p") == "Invalid Update Image"
    with pytest.raises(ValueError, match="updater is not running"):
        state.finish_update()
    call(state, "PUT", "/v1/configs/Network%20Settings/Host%20Name?value=den")
    call(state, "PUT", "/v1/configs:save_to_flash")
    assert state.start_update("/Usb0/update.u2p") == ""
    assert (state.updater_active, state.powered) == (True, False)
    state.finish_update()
    assert (state.firmware, state.powered, state.updater_active) == ("3.16", True, False)
    assert state.hostname == "den"
    assert call(state, "GET", "/v1/info")[1]["firmware_version"] == "3.16"
    assert "git_commit_hash" in call(state, "GET", "/v1/info")[1]
    snapshot = state.snapshot()
    assert snapshot["firmware"] == "3.16" and snapshot["password_set"] is False
    assert snapshot["events"][-2:] == [
        {"event": "firmware_flashed", "version": "3.16"},
        {"event": "power_on"},
    ]


def test_declined_or_mismatched_flash(state):
    (state.root / "Usb0" / "update.u2p").write_bytes(images.build_image("3.16"))
    state.start_update("/Usb0/update.u2p")
    state.finish_update(flash=False)
    assert (state.firmware, state.powered) == ("3.14d", True)
    state.faults = [Fault("firmware_mismatch", count=1, params={"version": "3.15"})]
    state.start_update("/Usb0/update.u2p")
    state.finish_update()
    assert state.firmware == "3.15"


def test_device_state_rejects_unknown_models(tmp_path):
    with pytest.raises(ValueError, match="unknown model 'c64'"):
        DeviceState(tmp_path, model="c64")
    old = DeviceState(tmp_path, firmware="3.10j", unique_id="0A0B0C")
    assert not old.has_rest and "Network Password" not in old.catalogue["Network Settings"]
    assert old.password == "" and old.ethernet_mac == "02:15:41:0A:0B:0C"
    assert old.used_bytes() == 0
