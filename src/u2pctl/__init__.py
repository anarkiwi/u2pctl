"""Manage 1541 Ultimate-II+ cartridges over Ethernet."""

from importlib.metadata import PackageNotFoundError, version

from .client import UltimateClient
from .discovery import discover
from .exceptions import UltimateError
from .models import DeviceInfo, DiscoveredDevice, DriveInfo, Model
from .versions import FirmwareVersion

try:
    __version__ = version("u2pctl")
except PackageNotFoundError:  # pragma: no cover
    __version__ = "0.0.0"

__all__ = [
    "DeviceInfo",
    "DiscoveredDevice",
    "DriveInfo",
    "FirmwareVersion",
    "Model",
    "UltimateClient",
    "UltimateError",
    "__version__",
    "discover",
]
