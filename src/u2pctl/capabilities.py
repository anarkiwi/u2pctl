"""What a device can do, derived from its model and firmware version.

Every rule cites upstream evidence in docs/protocol-research.md. A capability the table
cannot decide is reported as unknown, and the device's own answer then settles it: the
REST transport turns an unregistered route into UnsupportedOperationError.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .exceptions import UnsupportedOperationError
from .models import Model
from .versions import FirmwareVersion


class Capability(StrEnum):
    REST_API = "rest_api"
    UDP_IDENT = "udp_ident"
    NETWORK_PASSWORD = "network_password"
    INFO_BUILD_FIELDS = "info_build_fields"
    MULTI_DRIVE_MODES = "multi_drive_modes"
    POWEROFF = "poweroff"
    DATA_STREAMS = "data_streams"
    DEBUG_REGISTER = "debug_register"


@dataclass(frozen=True)
class _Rule:
    since: FirmwareVersion | None = None
    models: frozenset[Model] | None = None


_U64 = frozenset({Model.U64, Model.U64E, Model.U64E2})
_RULES = {
    Capability.REST_API: _Rule(since=FirmwareVersion(3, 11)),
    Capability.UDP_IDENT: _Rule(since=FirmwareVersion(3, 11)),
    Capability.NETWORK_PASSWORD: _Rule(since=FirmwareVersion(3, 12)),
    Capability.INFO_BUILD_FIELDS: _Rule(since=FirmwareVersion(3, 15)),
    Capability.MULTI_DRIVE_MODES: _Rule(models=frozenset(Model) - {Model.U2, Model.UNKNOWN}),
    Capability.POWEROFF: _Rule(models=_U64),
    Capability.DATA_STREAMS: _Rule(models=_U64),
    Capability.DEBUG_REGISTER: _Rule(models=_U64),
}


def supports(capability: Capability, model: Model, version: FirmwareVersion | None) -> bool | None:
    """True or False when the table decides it, None when it cannot."""
    rule = _RULES[capability]
    if rule.models is not None:
        if model is Model.UNKNOWN:
            return None
        if model not in rule.models:
            return False
    if rule.since is not None:
        if version is None:
            return None
        if version.release < rule.since:
            return False
    return True


def capabilities(model: Model, version: FirmwareVersion | None) -> dict[str, bool | None]:
    return {cap.value: supports(cap, model, version) for cap in Capability}


def require(capability: Capability, model: Model, version: FirmwareVersion | None) -> None:
    """Refuse an operation the table knows the device lacks; unknown is let through."""
    if supports(capability, model, version) is False:
        raise UnsupportedOperationError(
            f"{capability.value} is not available on {model.product_name} firmware {version}"
        )
