"""The simulator against independently derived protocol facts."""

from __future__ import annotations

import json

import pytest

from u2pctl.simulator import rest
from u2pctl.simulator.servers import ident_reply
from u2pctl.simulator.state import DeviceState


def _get(state, target, headers=None):
    response = rest.handle(state, "GET", target, headers or {}, b"")
    return response, (json.loads(response.body) if response.body else None)


def test_simulator_registers_only_upstream_routes(templates):
    upstream = templates.by_route()
    for (method, name, command), (_, params, _) in rest.ROUTES.items():
        assert (method, name, command) in upstream, f"{method} {name}:{command}"
        assert params in upstream[(method, name, command)], f"{method} {name}:{command}"


def test_simulator_takes_a_body_exactly_on_post():
    for (method, name, command), (_, _, needs_body) in rest.ROUTES.items():
        assert needs_body == (method == "POST"), f"{method} {name}:{command}"


def test_simulator_version_matches_fixture(fixture, tmp_path):
    data = fixture("version")
    response, body = _get(DeviceState(tmp_path), data["request"]["target"])
    assert (response.status, response.content_type) == (data["status"], "application/json")
    assert body == data["body"]


@pytest.mark.parametrize(
    ("name", "model", "firmware", "absent"),
    [
        ("info_u2p", "u2p", "3.14d", set()),
        ("info_u64", "u64e", "3.16", {"wifi_mac"}),
    ],
)
def test_simulator_info_has_the_documented_fields(fixture, tmp_path, name, model, firmware, absent):
    data = fixture(name)
    state = DeviceState(tmp_path, model=model, firmware=firmware)
    response, body = _get(state, data["request"]["target"])
    assert response.status == 200
    assert set(body) == set(data["body"]) - absent
    assert {k: type(v) for k, v in body.items()} == {k: type(data["body"][k]) for k in body}
    assert body["product"] == data["body"]["product"]
    assert body["firmware_version"] == firmware


def test_simulator_info_omits_unique_id_when_disabled(fixture, tmp_path):
    state = DeviceState(tmp_path)
    state.current["Network Settings"]["Unique ID"] = "None"
    _, body = _get(state, "/v1/info")
    assert set(body) == set(fixture("info_u2p")["body"]) - {"unique_id"}


def test_simulator_config_answers_have_the_documented_shape(fixture, tmp_path):
    state = DeviceState(tmp_path)
    _, categories = _get(state, fixture("configs_categories")["request"]["target"])
    assert set(categories) == set(fixture("configs_categories")["body"])
    assert set(fixture("configs_categories")["body"]["categories"]) <= set(categories["categories"])
    assert categories["errors"] == []

    values = fixture("configs_category")
    _, body = _get(state, values["request"]["target"])
    assert set(body) == set(values["body"])
    for item, value in values["body"]["Drive A Settings"].items():
        assert isinstance(body["Drive A Settings"][item], type(value)), item

    detail = fixture("configs_item")
    _, body = _get(state, detail["request"]["target"])
    assert set(body) == set(detail["body"])
    shapes = {frozenset(keys) for keys in detail["detail_keys"].values()}
    for item, described in body["Drive A Settings"].items():
        assert frozenset(described) in shapes, item
    for item, described in detail["body"]["Drive A Settings"].items():
        assert set(body["Drive A Settings"][item]) == set(described), item
    _, network = _get(state, "/v1/configs/Network%20Settings/Unique%20ID")
    assert sorted(network["Network Settings"]["Unique ID"]) == sorted(
        detail["detail_keys"]["string_with_presets"]
    )


def test_simulator_drives_have_the_documented_shape(fixture, tmp_path):
    data = fixture("drives")
    _, body = _get(DeviceState(tmp_path), data["request"]["target"])
    assert set(body) == set(data["body"])
    assert len(body["drives"]) == len(data["body"]["drives"])
    for ours, documented in zip(body["drives"], data["body"]["drives"], strict=True):
        assert list(ours) == list(documented)
        (name,) = ours
        assert {k: type(v) for k, v in ours[name].items()} == {
            k: type(v) for k, v in documented[name].items()
        }


def test_simulator_forbidden_matches_fixture(fixture, tmp_path):
    data = fixture("forbidden")
    state = DeviceState(tmp_path, password="s3cret")
    for headers in ({}, {"X-Password": "wrong"}):
        response, body = _get(state, data["request"]["target"], headers)
        assert (response.status, response.content_type) == (data["status"], "application/json")
        assert body == data["body"]
    response, _ = _get(state, data["request"]["target"], {"X-Password": "s3cret"})
    assert response.status == 200


@pytest.mark.parametrize(
    ("model", "password", "unique_id"),
    [("u2p", "", "Default"), ("u2p", "pw", "None"), ("u64e", "pw", "Default"), ("u64", "", "None")],
)
def test_simulator_ident_json_has_the_documented_fields(
    fixture, tmp_path, model, password, unique_id
):
    data = fixture("ident_json")
    state = DeviceState(tmp_path, model=model, password=password)
    state.current["Network Settings"]["Unique ID"] = unique_id
    reply = json.loads(ident_reply(state, data["request"].encode()))
    expected = set(data["always"])
    expected |= set(data["u64_only"]) if model.startswith("u64") else set()
    expected |= set(data["when_password_set"]) if password else set()
    expected |= set(data["when_unique_id_set"]) if unique_id != "None" else set()
    assert set(reply) == expected
    assert reply["your_string"] == data["reply"]["your_string"]
    assert len(reply["your_string"]) == data["token_limit"]
    assert reply.get("password_protected", True) is True
    assert reply["menu_header"] == f"*** {reply['product']} ***"
    assert {k: type(v) for k, v in reply.items() if k in data["reply"]} == {
        k: type(v) for k, v in data["reply"].items() if k in reply
    }


def test_simulator_ident_json_echoes_a_short_or_missing_token(tmp_path):
    state = DeviceState(tmp_path)
    assert json.loads(ident_reply(state, b"jsonabc"))["your_string"] == "abc"
    assert json.loads(ident_reply(state, b"json"))["your_string"] == ""


def test_simulator_ident_csv_matches_fixture(fixture, tmp_path):
    data = fixture("ident_csv")
    state = DeviceState(tmp_path, firmware="3.16", hostname=data["hostname"])
    assert state.menu_header() == data["menu_header"]
    assert ident_reply(state, data["request"].encode()).decode() == data["reply"]
    assert ident_reply(state, b"hi").decode() == f"hi,{data['hostname']},{data['menu_header']}"
