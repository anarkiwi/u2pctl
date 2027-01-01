"""A network-accessible Ultimate device simulator for development and tests.

Nothing in this package imports the production client: its protocol behaviour is written
from the firmware sources and documentation, so that client and simulator cannot agree
on a shared mistake.
"""

from .control import FAULTS, SimControl
from .device import DEMO_FLEET, DeviceSpec, SimulatedDevice
from .images import build_image

__all__ = ["DEMO_FLEET", "FAULTS", "DeviceSpec", "SimControl", "SimulatedDevice", "build_image"]
