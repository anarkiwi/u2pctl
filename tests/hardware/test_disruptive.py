"""Pausing and resetting the C64 attached to a physical device."""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.hardware, pytest.mark.hardware_disruptive]


def test_pause_then_resume(device):
    before = device.info()
    try:
        device.machine("pause")
        assert device.info() == before
    finally:
        device.machine("resume")
    assert device.api_version()


def test_reset_keeps_the_device_on_the_network(device):
    before = device.info()
    settings = device.config_all()
    device.machine("reset")
    assert device.info() == before
    assert device.config_all() == settings
