"""Reduce the upstream OpenAPI description of the Ultimate REST API to a fact inventory.

The inventory lists, for every operation, its method, path template, operation id, query
parameters and response codes. It carries no prose, so it can be committed as a fixture.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

METHODS = ("get", "put", "post", "delete", "patch", "head", "options")


def _resolve(document: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        target: Any = document
        for key in node["$ref"].removeprefix("#/").split("/"):
            target = target[key]
        node = target
    return node


def build_inventory(document: dict[str, Any], commit: str = "") -> dict[str, Any]:
    """The inventory of one parsed OpenAPI document."""
    operations = []
    for path, item in document.get("paths", {}).items():
        shared = item.get("parameters", [])
        for method in METHODS:
            if method not in item:
                continue
            operation = item[method]
            parameters = [
                _resolve(document, p) for p in [*shared, *operation.get("parameters", [])]
            ]
            operations.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "operationId": operation.get("operationId", ""),
                    "query": [
                        {"name": p["name"], "required": bool(p.get("required", False))}
                        for p in parameters
                        if p.get("in") == "query"
                    ],
                    "responses": sorted(str(code) for code in operation.get("responses", {})),
                }
            )
    operations.sort(key=lambda o: (o["path"], o["method"]))
    return {
        "upstream_version": str(document.get("info", {}).get("version", "")),
        "upstream_commit": commit,
        "operations": operations,
    }


def upstream_commit(source: Path) -> str:
    """The commit of the git checkout that holds ``source``, or an empty string."""
    try:
        return subprocess.run(
            ["git", "-C", str(source.parent), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def render(inventory: dict[str, Any]) -> str:
    return json.dumps(inventory, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="upstream OpenAPI YAML")
    parser.add_argument("--output", type=Path, help="inventory JSON (default: stdout)")
    parser.add_argument("--commit", help="upstream commit (default: read from the checkout)")
    args = parser.parse_args(argv)
    document = yaml.safe_load(args.input.read_text(encoding="utf-8"))
    commit = args.commit if args.commit is not None else upstream_commit(args.input)
    text = render(build_inventory(document, commit))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
