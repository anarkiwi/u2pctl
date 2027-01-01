"""UDP ident discovery against simulators on loopback."""

from __future__ import annotations

import pytest

from u2pctl.discovery import Target, discover
from u2pctl.models import Model

ANSWER_WINDOW = 0.5
SILENCE_WINDOW = 0.2


def target(sim) -> Target:
    return Target(sim.host, sim.ports["discovery_port"])


def test_one_device_is_identified(sim):
    result = discover([target(sim)], timeout=ANSWER_WINDOW)
    (device,) = result.devices
    assert (device.address, device.port) == (sim.host, sim.ports["discovery_port"])
    assert device.firmware_version == "3.14d"
    assert device.hostname == sim.state.hostname
    assert device.unique_id == "A1B2C3"
    assert device.menu_header == sim.state.menu_header()
    assert device.model is Model.U2P
    assert device.password_protected is False
    assert (result.malformed, result.duplicates, result.send_errors) == ([], 0, [])


def test_several_devices_sorted_by_hostname(make_sim):
    sims = [
        make_sim(name="c", unique_id="CCCCCC", hostname="zulu"),
        make_sim(name="a", unique_id="AAAAAA", hostname="alpha", model="u64e", firmware="3.16"),
        make_sim(name="b", unique_id="BBBBBB", hostname="mike", model="u2pl"),
    ]
    result = discover([target(s) for s in sims], timeout=ANSWER_WINDOW)
    assert [d.hostname for d in result.devices] == ["alpha", "mike", "zulu"]
    assert [d.model for d in result.devices] == [Model.U64E, Model.U2PL, Model.U2P]
    assert [d.core_version for d in result.devices] == ["1.49", "", ""]
    assert {d.port for d in result.devices} == {s.ports["discovery_port"] for s in sims}


def test_same_device_asked_twice_is_reported_once(sim):
    result = discover([target(sim), target(sim)], timeout=ANSWER_WINDOW)
    assert len(result.devices) == 1
    assert result.duplicates == 1


def test_password_protected_flag(make_sim):
    locked = make_sim(password="s3cret")
    (device,) = discover([target(locked)], timeout=ANSWER_WINDOW).devices
    assert device.password_protected is True
    assert "s3cret" not in repr(device)


def test_truncated_reply_is_reported_as_malformed(sim):
    sim.control.fault("udp_truncated")
    result = discover([target(sim)], timeout=ANSWER_WINDOW)
    assert not result.devices
    (problem,) = result.malformed
    assert problem.startswith(f"{sim.host}:{sim.ports['discovery_port']}: ")


def silent(make_sim, how: str):
    if how == "old_firmware":
        return make_sim(firmware="3.10")
    sim = make_sim()
    if how == "fault":
        sim.control.fault("udp_silent")
    elif how == "powered_off":
        sim.control.power("off")
    else:
        sim.state.current["Network Settings"]["Ultimate Ident Service"] = "Disabled"
    return sim


@pytest.mark.parametrize("how", ["fault", "old_firmware", "powered_off", "service_disabled"])
def test_no_answer(make_sim, how):
    result = discover([target(silent(make_sim, how))], timeout=SILENCE_WINDOW)
    assert (result.devices, result.malformed, result.duplicates) == ([], [], 0)


def test_silent_device_does_not_hide_the_others(make_sim):
    quiet, loud = make_sim(unique_id="111111"), make_sim(unique_id="222222")
    quiet.control.fault("udp_silent")
    result = discover([target(quiet), target(loud)], timeout=ANSWER_WINDOW)
    assert [d.unique_id for d in result.devices] == ["222222"]
