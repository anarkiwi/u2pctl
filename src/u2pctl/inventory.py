"""Hardware and firmware inventory of a device."""

from __future__ import annotations

from typing import Any

from .capabilities import capabilities
from .client import UltimateClient
from .models import to_jsonable


def gather(client: UltimateClient) -> dict[str, Any]:
    """Identity, versions, capabilities and drives. Contains no credentials."""
    info = client.info()
    record: dict[str, Any] = {
        "host": client.host,
        "model": info.model.value,
        **to_jsonable(info),
        "api_version": client.api_version(),
        "capabilities": capabilities(info.model, info.version),
        "drives": to_jsonable(client.drives()),
    }
    return record
