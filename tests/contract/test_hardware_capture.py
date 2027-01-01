"""The client and the simulator against sanitized responses of a physical Ultimate II+."""

from __future__ import annotations

import json
from urllib.parse import unquote

import httpx
import pytest

from u2pctl import UltimateClient
from u2pctl.backup import create_backup
from u2pctl.discovery import parse_reply
from u2pctl.models import Model
from u2pctl.simulator import rest
from u2pctl.simulator.servers import ident_reply
from u2pctl.simulator.state import DeviceState

from .conftest import load_fixture

CAPTURE = load_fixture("hardware_u2p_3.15a")
RESPONSES = CAPTURE["responses"]
PREFIX = "/v1/configs/"
CONFIG = {
    path[len(PREFIX) :]: body[path[len(PREFIX) :]]
    for path, body in RESPONSES.items()
    if path.startswith(PREFIX)
}


@pytest.fixture(name="replay")
def replay_fixture():
    def answer(request: httpx.Request) -> httpx.Response:
        body = RESPONSES.get(unquote(request.url.raw_path.decode()))
        return httpx.Response(200, json=body) if body else httpx.Response(404)

    with UltimateClient("capture", http_transport=httpx.MockTransport(answer)) as client:
        yield client


@pytest.fixture(name="simulated")
def simulated_fixture(tmp_path):
    state = DeviceState(tmp_path, model="u2p", firmware=CAPTURE["provenance"]["firmware_version"])

    def get(target: str) -> dict:
        return json.loads(rest.handle(state, "GET", target, {}, b"").body)

    return state, get


def test_capture_is_marked_as_hardware():
    provenance = CAPTURE["provenance"]
    assert provenance["hardware_capture"] is True and provenance["synthetic"] is False


def test_client_reads_the_captured_device(replay):
    info = replay.info()
    assert (info.model, info.product, str(info.version)) == (Model.U2P, "Ultimate II+", "3.15a")
    assert replay.api_version() == RESPONSES["/v1/version"]["version"]
    assert replay.config_categories() == list(CONFIG)
    assert replay.config_all() == CONFIG


def test_client_lists_every_captured_drive(replay):
    drives = {drive.name: drive for drive in replay.drives()}
    assert list(drives) == [next(iter(entry)) for entry in RESPONSES["/v1/drives"]["drives"]]
    assert (drives["a"].enabled, drives["a"].bus_id, drives["a"].type) == (True, 8, "1571")
    assert drives["Printer Emulation"].bus_id == 4 and drives["Printer Emulation"].type == ""
    assert drives["IEC Drive"].partitions == [{"id": 1, "path": "/Temp/"}]


def test_backup_of_the_captured_device_leaves_the_password_out(replay):
    backup = create_backup(replay)
    assert backup.redacted == ["Network Settings/Network Password"]
    assert "Network Password" not in backup.config["Network Settings"]
    assert backup.config["Drive A Settings"] == CONFIG["Drive A Settings"]


def test_client_parses_the_captured_ident_reply():
    reply = RESPONSES["udp ident"]
    device = parse_reply(json.dumps(reply).encode(), "192.0.2.1", 64, reply["your_string"])
    assert (device.model, device.firmware_version) == (Model.U2P, "3.15a")
    assert device.password_protected is False


@pytest.mark.parametrize("target", ["/v1/version", "/v1/info"])
def test_simulator_answers_with_the_captured_fields(simulated, target):
    _state, get = simulated
    assert set(get(target)) == set(RESPONSES[target])


def test_simulator_settings_exist_on_the_captured_device(simulated):
    state, _get = simulated
    assert set(state.current) <= set(CONFIG)
    for category, items in state.current.items():
        assert set(items) <= set(CONFIG[category]), category
        for item, value in items.items():
            assert type(value) is type(CONFIG[category][item]), f"{category}/{item}"


def test_simulator_drives_a_and_b_have_the_captured_fields(simulated):
    _state, get = simulated
    simulated_drives = {k: v for entry in get("/v1/drives")["drives"] for k, v in entry.items()}
    captured = {k: v for entry in RESPONSES["/v1/drives"]["drives"] for k, v in entry.items()}
    for name in "ab":
        assert set(simulated_drives[name]) == set(captured[name])


def test_simulator_ident_reply_has_the_captured_fields(simulated):
    state, _get = simulated
    assert set(json.loads(ident_reply(state, b"jsontoken"))) == set(RESPONSES["udp ident"])
