"""The committed endpoint inventory and the tool that generates it."""

from __future__ import annotations

import json
import re

import pytest
import yaml

SYNTHETIC_OPENAPI = """
openapi: '3.1.0'
info: {title: t, version: '9.9', description: prose}
components:
  parameters:
    Token: {name: token, in: query, required: true, description: prose}
paths:
  /v1/things/{thing}:act:
    parameters:
      - {name: thing, in: path, required: true}
    put:
      operationId: actOnThing
      summary: prose
      parameters:
        - $ref: '#/components/parameters/Token'
        - {name: mode, in: query}
      responses: {'404': {description: d}, '200': {description: d}}
  /v1/things:
    get:
      operationId: listThings
      responses: {'200': {description: d}}
"""


def test_inventory_holds_only_facts(inventory):
    assert set(inventory) == {"upstream_version", "upstream_commit", "operations"}
    assert re.fullmatch(r"[0-9a-f]{40}", inventory["upstream_commit"])
    assert inventory["upstream_version"]
    seen = set()
    for op in inventory["operations"]:
        assert set(op) == {"method", "path", "operationId", "query", "responses"}
        assert op["path"].startswith("/v1/")
        assert all(set(q) == {"name", "required"} for q in op["query"])
        assert all(re.fullmatch(r"\d{3}", code) for code in op["responses"])
        seen.add((op["method"], op["path"]))
    assert len(seen) == len(inventory["operations"])


def test_fixtures_readme_records_the_inventory_commit(inventory, fixtures_dir):
    assert inventory["upstream_commit"] in (fixtures_dir / "README.md").read_text()


def test_every_fixture_states_its_provenance(fixtures_dir):
    hand_written = sorted(
        set(fixtures_dir.glob("*.json")) - {fixtures_dir / "rest_endpoints_u2.json"}
    )
    assert len(hand_written) >= 12
    for path in hand_written:
        provenance = json.loads(path.read_text())["provenance"]
        assert provenance["source"] and provenance["shows"], path.name
        from_hardware = path.name.startswith("hardware_")
        assert provenance["hardware_capture"] is from_hardware
        assert provenance["synthetic"] is not from_hardware


def test_build_inventory_extracts_operations(inventory_tool):
    result = inventory_tool.build_inventory(yaml.safe_load(SYNTHETIC_OPENAPI), "abc")
    assert result == {
        "upstream_version": "9.9",
        "upstream_commit": "abc",
        "operations": [
            {
                "method": "GET",
                "path": "/v1/things",
                "operationId": "listThings",
                "query": [],
                "responses": ["200"],
            },
            {
                "method": "PUT",
                "path": "/v1/things/{thing}:act",
                "operationId": "actOnThing",
                "query": [
                    {"name": "token", "required": True},
                    {"name": "mode", "required": False},
                ],
                "responses": ["200", "404"],
            },
        ],
    }


def test_tool_cli_writes_the_inventory(inventory_tool, tmp_path, capsys):
    source = tmp_path / "api.yaml"
    source.write_text(SYNTHETIC_OPENAPI)
    output = tmp_path / "out" / "inventory.json"
    assert inventory_tool.main(["--input", str(source), "--output", str(output)]) == 0
    written = json.loads(output.read_text())
    assert written["upstream_commit"] == inventory_tool.upstream_commit(source)
    assert [op["operationId"] for op in written["operations"]] == ["listThings", "actOnThing"]
    assert "prose" not in output.read_text()
    assert inventory_tool.main(["--input", str(source), "--commit", "f00"]) == 0
    assert json.loads(capsys.readouterr().out)["upstream_commit"] == "f00"


def test_upstream_commit_is_empty_outside_a_checkout(inventory_tool, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert inventory_tool.upstream_commit(tmp_path / "api.yaml") == ""


def test_committed_inventory_matches_upstream(inventory, inventory_tool, upstream_openapi):
    if not upstream_openapi.exists():
        pytest.skip("upstream firmware sources are not cached")
    document = yaml.safe_load(upstream_openapi.read_text(encoding="utf-8"))
    regenerated = inventory_tool.build_inventory(document, inventory["upstream_commit"])
    assert regenerated == inventory
