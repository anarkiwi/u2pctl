"""The portable configuration backup file.

A backup holds configuration settings only. It does not contain files from the device's
storage, and it is not a firmware image.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__ as _tool_version
from .client import ConfigTree, UltimateClient
from .exceptions import ConfigurationError
from .models import DeviceInfo, Model
from .settings import redact

FORMAT = "u2pctl-config-backup"
SCHEMA_VERSION = 1


def atomic_write(path: Path, data: bytes | str, *, overwrite: bool = True) -> None:
    """Write through a temporary file in the same directory, then rename into place."""
    if path.exists() and not overwrite:
        raise ConfigurationError(f"{path} exists; pass --force to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
        Path(temp).replace(path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            Path(temp).unlink()


@dataclass
class Backup:
    config: ConfigTree
    device: dict[str, str] = field(default_factory=dict)
    created_utc: str = ""
    redacted: list[str] = field(default_factory=list)
    includes_secrets: bool = False
    tool_version: str = ""

    @property
    def model(self) -> Model:
        value = str(self.device.get("model", ""))
        return Model(value) if value in {m.value for m in Model} else Model.UNKNOWN

    def to_json(self) -> dict[str, Any]:
        return {
            "format": FORMAT,
            "schema_version": SCHEMA_VERSION,
            "kind": "configuration",
            "created_utc": self.created_utc,
            "tool_version": self.tool_version,
            "device": self.device,
            "includes_secrets": self.includes_secrets,
            "redacted": self.redacted,
            "config": self.config,
        }

    def dumps(self) -> str:
        return json.dumps(self.to_json(), indent=2, sort_keys=False) + "\n"

    def compatibility_warnings(self, info: DeviceInfo) -> list[str]:
        """Reasons to look twice before restoring this backup onto ``info``'s device."""
        warnings = []
        if self.device.get("model") not in (None, "", info.model.value):
            warnings.append(
                f"backup is from a {self.device.get('product')}, the device is a {info.product}"
            )
        if self.device.get("firmware_version") not in (None, "", info.firmware_version):
            warnings.append(
                f"backup was taken on firmware {self.device.get('firmware_version')}, "
                f"the device runs {info.firmware_version}: settings may have been renamed"
            )
        if (
            self.device.get("unique_id")
            and info.unique_id
            and self.device["unique_id"] != info.unique_id
        ):
            warnings.append(
                f"backup is from device {self.device['unique_id']}, not {info.unique_id}"
            )
        return warnings


def create_backup(client: UltimateClient, *, include_secrets: bool = False) -> Backup:
    """Read the device's configuration into a backup. Secrets are left out by default."""
    info = client.info()
    config = client.config_all()
    removed: list[str] = []
    if not include_secrets:
        config, removed = redact(config)
    return Backup(
        config=config,
        device={
            "product": info.product,
            "model": info.model.value,
            "firmware_version": info.firmware_version,
            "fpga_version": info.fpga_version,
            "core_version": info.core_version,
            "hostname": info.hostname,
            "unique_id": info.unique_id,
        },
        created_utc=datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        redacted=removed,
        includes_secrets=include_secrets,
        tool_version=_tool_version,
    )


def parse_backup(data: Any, source: str = "backup") -> Backup:
    """Accept a backup document, or a bare ``{category: {item: value}}`` tree."""
    if not isinstance(data, dict):
        raise ConfigurationError(f"{source}: not a JSON object")
    if "format" not in data:
        return Backup(config=_check_tree(data, source))
    if data.get("format") != FORMAT:
        raise ConfigurationError(f"{source}: not a u2pctl configuration backup")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ConfigurationError(
            f"{source}: backup schema {data.get('schema_version')} is not supported "
            f"(this version reads schema {SCHEMA_VERSION})"
        )
    device = data.get("device", {})
    return Backup(
        config=_check_tree(data.get("config"), source),
        device={str(k): str(v) for k, v in device.items()} if isinstance(device, dict) else {},
        created_utc=str(data.get("created_utc", "")),
        redacted=[str(r) for r in data.get("redacted", [])],
        includes_secrets=bool(data.get("includes_secrets", False)),
        tool_version=str(data.get("tool_version", "")),
    )


def load_backup(path: Path) -> Backup:
    try:
        return parse_backup(json.loads(path.read_text(encoding="utf-8")), str(path))
    except OSError as exc:
        raise ConfigurationError(f"cannot read {path}: {exc.strerror}") from exc
    except ValueError as exc:
        raise ConfigurationError(f"{path}: not valid JSON ({exc})") from exc


def _check_tree(tree: Any, source: str) -> ConfigTree:
    if not isinstance(tree, dict):
        raise ConfigurationError(f"{source}: 'config' must map categories to settings")
    for category, items in tree.items():
        if not isinstance(items, dict):
            raise ConfigurationError(f"{source}: category {category!r} must be an object")
        for item, value in items.items():
            if isinstance(value, bool) or not isinstance(value, str | int):
                raise ConfigurationError(
                    f"{source}: {category}/{item} must be a string or an integer"
                )
    return tree
