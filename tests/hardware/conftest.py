"""Opt-in tests against a physical Ultimate, configured only through the environment.

    U2PCTL_HW_HOST=192.168.1.64 pytest tests/hardware -m hardware

``U2PCTL_HW_HOST``               address of the device; without it every test is skipped
``U2PCTL_HW_PASSWORD``           its network password, if one is set
``U2PCTL_HW_ALLOW_MUTATING=1``   also run tests that change volatile state and revert it
``U2PCTL_HW_ALLOW_DISRUPTIVE=1`` also run tests that pause and reset the C64
``U2PCTL_HW_SCRATCH_DIR``        device directory for temporary files [default: /Temp]
``U2PCTL_HW_TIMEOUT``            seconds to wait for the device [default: 10]
``U2PCTL_HW_HTTP_PORT``, ``_FTP_PORT``, ``_TCP_PORT``, ``_DISCOVERY_PORT``
                                 only for pointing the suite at a simulator

No test writes settings to flash, and none stages or installs firmware.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from u2pctl.client import UltimateClient

GATES = {
    "hardware_mutating": "U2PCTL_HW_ALLOW_MUTATING",
    "hardware_disruptive": "U2PCTL_HW_ALLOW_DISRUPTIVE",
}


@dataclass(frozen=True)
class Target:
    host: str
    password: str | None
    timeout: float
    http_port: int
    ftp_port: int
    tcp_port: int
    discovery_port: int
    scratch_dir: str


def _port(name: str, default: int) -> int:
    return int(os.environ.get(f"U2PCTL_HW_{name}_PORT", default))


@pytest.fixture(autouse=True)
def hardware_gate(request: pytest.FixtureRequest) -> None:
    """Every test here is opt-in, and the riskier kinds need their own switch."""
    assert request.node.get_closest_marker("hardware"), "hardware tests must be marked 'hardware'"
    for marker, variable in GATES.items():
        if request.node.get_closest_marker(marker) and os.environ.get(variable) != "1":
            pytest.skip(f"set {variable}=1 to run {marker} tests")


@pytest.fixture(scope="session")
def target() -> Target:
    host = os.environ.get("U2PCTL_HW_HOST")
    if not host:
        pytest.skip("set U2PCTL_HW_HOST to run the hardware tests")
    return Target(
        host=host,
        password=os.environ.get("U2PCTL_HW_PASSWORD") or None,
        timeout=float(os.environ.get("U2PCTL_HW_TIMEOUT", "10")),
        http_port=_port("HTTP", 80),
        ftp_port=_port("FTP", 21),
        tcp_port=_port("TCP", 64),
        discovery_port=_port("DISCOVERY", 64),
        scratch_dir=os.environ.get("U2PCTL_HW_SCRATCH_DIR", "/Temp"),
    )


@pytest.fixture
def device(target: Target) -> Iterator[UltimateClient]:
    with UltimateClient(
        target.host,
        password=target.password,
        http_port=target.http_port,
        ftp_port=target.ftp_port,
        tcp_port=target.tcp_port,
        timeout=target.timeout,
    ) as client:
        yield client
