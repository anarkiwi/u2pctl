"""Fixtures shared by the contract tests: the committed protocol facts."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "contract"
UPSTREAM_OPENAPI = ROOT / ".cache/upstream/1541ultimate/doc/api/rest_api_openapi_u2.yaml"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(name="fixture")
def fixture_loader():
    return load_fixture


@pytest.fixture(name="inventory", scope="session")
def inventory_fixture() -> dict[str, Any]:
    return load_fixture("rest_endpoints_u2")


@pytest.fixture(name="inventory_tool", scope="session")
def inventory_tool_fixture():
    spec = importlib.util.spec_from_file_location(
        "openapi_inventory", ROOT / "tools" / "openapi_inventory.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="fixtures_dir", scope="session")
def fixtures_dir_fixture() -> Path:
    return FIXTURES


@pytest.fixture(name="upstream_openapi", scope="session")
def upstream_openapi_fixture() -> Path:
    return UPSTREAM_OPENAPI


class Templates:
    """The inventory's operations, matchable against a concrete request target."""

    def __init__(self, inventory: dict[str, Any]) -> None:
        self.operations = inventory["operations"]
        self._compiled = [
            (
                op,
                re.compile(
                    "".join(
                        "[^/:?]+" if part.startswith("{") else re.escape(part)
                        for part in re.split(r"(\{[^}]+\})", op["path"])
                    )
                ),
            )
            for op in self.operations
        ]

    def match(self, method: str, path: str) -> list[dict[str, Any]]:
        return [
            op for op, regex in self._compiled if op["method"] == method and regex.fullmatch(path)
        ]

    def by_route(self) -> dict[tuple[str, str, str], list[dict[str, bool]]]:
        """Query parameters (name to required) per (method, route, command)."""
        table: dict[tuple[str, str, str], list[dict[str, bool]]] = {}
        for op in self.operations:
            rest, _, command = op["path"].removeprefix("/v1/").partition(":")
            key = (op["method"], rest.split("/")[0], command or "none")
            table.setdefault(key, []).append({q["name"]: q["required"] for q in op["query"]})
        return table


@pytest.fixture(name="templates", scope="session")
def templates_fixture(inventory) -> Templates:
    return Templates(inventory)
