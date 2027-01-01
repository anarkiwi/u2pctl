"""Identity, inventory and configuration over REST against simulators."""

from __future__ import annotations

import pytest

from u2pctl.backup import create_backup, parse_backup
from u2pctl.exceptions import ApiError, DeviceUnreachableError
from u2pctl.inventory import gather
from u2pctl.models import Model
from u2pctl.settings import apply_plan, make_plan, validate_plan

DRIVE_A = "Drive A Settings"
CARTRIDGE = "C64 and Cartridge Settings"
NETWORK = "Network Settings"


@pytest.mark.parametrize(
    ("model", "firmware", "expected_model", "has_build_fields"),
    [
        ("u2p", "3.14d", Model.U2P, False),
        ("u64e", "3.16", Model.U64E, True),
        ("u2pl", "3.15", Model.U2PL, True),
    ],
)
def test_info_and_inventory(
    make_sim, client_for, model, firmware, expected_model, has_build_fields
):
    sim = make_sim(model=model, firmware=firmware, unique_id="ABCDEF")
    client = client_for(sim)
    info = client.info()
    assert (info.model, info.firmware_version) == (expected_model, firmware)
    assert (info.hostname, info.unique_id) == (sim.state.hostname, "ABCDEF")
    assert (info.core_version != "") == expected_model.is_u64_family
    assert (info.ethernet_mac == "02:15:41:AB:CD:EF") == has_build_fields
    assert client.api_version() == "0.1"

    record = gather(client)
    assert record["model"] == expected_model.value
    assert record["api_version"] == "0.1"
    assert record["capabilities"]["poweroff"] is expected_model.is_u64_family
    assert record["capabilities"]["info_build_fields"] is has_build_fields
    assert [d["name"] for d in record["drives"]] == ["a", "b", "softiec"]
    assert not any("password" in key.lower() for key in record)


def test_info_cache_is_refreshed_only_on_request(sim, client):
    first = client.info()
    before = sim.state.request_count
    assert client.info(cached=True) is first
    assert sim.state.request_count == before
    sim.state.current[NETWORK]["Host Name"] = "renamed"
    assert client.info(cached=True).hostname != "renamed"
    assert client.info().hostname == "renamed"


def test_firmware_before_rest_drops_the_connection(make_sim, client_for):
    client = client_for(make_sim(firmware="3.10"))
    with pytest.raises(DeviceUnreachableError):
        client.info()
    with pytest.raises(DeviceUnreachableError):
        gather(client)


def test_categories_and_exact_names(sim, client):
    categories = client.config_categories()
    assert categories == list(sim.state.catalogue)
    assert {DRIVE_A, "Drive B Settings", CARTRIDGE, NETWORK} <= set(categories)
    assert client.config_category(DRIVE_A)["Drive Bus ID"] == 8
    assert client.config_category("Drive B Settings")["Drive Bus ID"] == 9
    assert client.config_category(CARTRIDGE)["DMA Load Mimics ID:"] == 8
    assert client.config_category("drive a settings") == client.config_category(DRIVE_A)
    assert set(client.config_all()) == set(categories)


@pytest.mark.parametrize("firmware", ["3.14d", "3.16"])
@pytest.mark.parametrize("name", ["Drive*", "No Such Settings", "Drive ? Settings"])
def test_patterns_and_unknown_categories_are_refused(make_sim, client_for, firmware, name):
    client = client_for(make_sim(firmware=firmware))
    with pytest.raises(ApiError) as raised:
        client.config_category(name)
    assert raised.value.status == 404


def test_details_describe_each_kind_of_item(client):
    details = client.config_details(DRIVE_A)
    assert details["Drive Type"] == {
        "current": "1541",
        "values": ["1541", "1571", "1581"],
        "default": "1541",
    }
    assert (details["Drive Bus ID"]["min"], details["Drive Bus ID"]["max"]) == (8, 11)
    assert details["ROM for 1541 mode"] == {"current": "1541.rom", "default": "1541.rom"}


def test_set_is_volatile_until_saved(sim, client):
    client.config_set(DRIVE_A, "Drive Bus ID", 10)
    client.config_set(CARTRIDGE, "DMA Load Mimics ID:", 9)
    client.config_set(DRIVE_A, "Drive Type", "1581")
    assert client.config_category(DRIVE_A)["Drive Bus ID"] == 10
    assert client.config_category(CARTRIDGE)["DMA Load Mimics ID:"] == 9
    assert sim.control.state()["stale_categories"] == [CARTRIDGE, DRIVE_A]

    sim.control.power("cycle")
    assert client.config_category(DRIVE_A)["Drive Bus ID"] == 8
    assert client.config_category(DRIVE_A)["Drive Type"] == "1541"

    client.config_set(DRIVE_A, "Drive Bus ID", 11)
    assert client.config_save_to_flash() == [DRIVE_A]
    assert client.config_save_to_flash() == []
    sim.control.power("cycle")
    assert client.config_category(DRIVE_A)["Drive Bus ID"] == 11


def test_load_from_flash_and_reset_to_default(sim, client):
    client.config_set(DRIVE_A, "Drive Bus ID", 10)
    client.config_save_to_flash()
    client.config_set(DRIVE_A, "Drive Bus ID", 11)
    client.config_load_from_flash()
    assert client.config_category(DRIVE_A)["Drive Bus ID"] == 10
    client.config_reset_to_default()
    assert client.config_category(DRIVE_A)["Drive Bus ID"] == 8
    assert sim.state.flash[DRIVE_A]["Drive Bus ID"] == 10


def test_set_refuses_bad_values_and_names(sim, client):
    cases = [
        (DRIVE_A, "Drive Bus ID", 99, "outside of the allowable range"),
        (DRIVE_A, "Drive Type", "1551", "not a valid choice"),
        (DRIVE_A, "No Such Item", 1, "not a valid item name"),
        ("No Such Settings", "Drive", "Enabled", "not a valid configuration category"),
    ]
    before = sim.control.state()["current"]
    for category, item, value, message in cases:
        with pytest.raises(ApiError, match=message) as raised:
            client.config_set(category, item, value)
        assert raised.value.status == 400
    assert sim.control.state()["current"] == before


def test_apply_keeps_what_the_device_accepts(client):
    errors = client.config_apply(
        {
            DRIVE_A: {"Drive Bus ID": 99, "No Such Item": 1, "Drive Type": "1571"},
            CARTRIDGE: {},
            "Drive B Settings": {"Drive": "enabled"},
        }
    )
    assert len(errors) == 2
    assert any("allowable range (8-11)" in e for e in errors)
    assert any("'No Such Item' is not a valid item name" in e for e in errors)
    assert client.config_category(DRIVE_A)["Drive Type"] == "1571"
    assert client.config_category(DRIVE_A)["Drive Bus ID"] == 8
    assert client.config_category("Drive B Settings")["Drive"] == "Enabled"


def test_config_reject_fault_hits_only_the_matching_item(sim, client):
    sim.control.fault("config_reject", match=f"{DRIVE_A}/Drive Type")
    with pytest.raises(ApiError, match="not a valid choice"):
        client.config_set(DRIVE_A, "Drive Type", "1571")
    client.config_set(DRIVE_A, "Drive Bus ID", 9)
    settings = client.config_category(DRIVE_A)
    assert (settings["Drive Type"], settings["Drive Bus ID"]) == ("1541", 9)
    sim.control.clear_faults()
    client.config_set(DRIVE_A, "Drive Type", "1571")
    assert client.config_category(DRIVE_A)["Drive Type"] == "1571"


def drift(client) -> None:
    client.config_set(DRIVE_A, "Drive Bus ID", 10)
    client.config_set(CARTRIDGE, "Fast Reset", "Enabled")
    client.config_set(NETWORK, "Host Name", "changed-name")


def test_backup_restore_round_trip(client):
    backup = parse_backup(create_backup(client).to_json())
    original = client.config_all()
    drift(client)

    plan = make_plan(backup.config, client.config_all())
    assert sorted(c.key for c in plan.changes) == [
        f"{CARTRIDGE}/Fast Reset",
        f"{DRIVE_A}/Drive Bus ID",
    ]
    assert f"{NETWORK}/Host Name" in plan.excluded
    assert not plan.missing
    validate_plan(client, plan)
    assert not plan.invalid

    report = apply_plan(client, plan)
    assert report.ok and not report.partial
    assert sorted(report.applied) == sorted(c.key for c in plan.changes)
    assert report.saved_to_flash is None
    restored = client.config_all()
    assert restored[NETWORK]["Host Name"] == "changed-name"
    assert {**restored, NETWORK: original[NETWORK]} == original
    assert not make_plan(backup.config, restored).changes


def test_restore_with_device_specific_settings_and_save(sim, client):
    backup, original = create_backup(client), client.config_all()
    drift(client)
    client.config_save_to_flash()
    plan = make_plan(backup.config, client.config_all(), include_device_specific=True)
    assert f"{NETWORK}/Host Name" in {c.key for c in plan.changes}
    report = apply_plan(client, plan, save=True)
    assert report.ok
    assert set(report.saved_to_flash) == {CARTRIDGE, DRIVE_A, NETWORK}
    sim.control.power("cycle")
    assert client.config_all() == original
    assert client.info().hostname == backup.device["hostname"]


def test_partial_apply_is_reported_and_not_saved(sim, client):
    backup = create_backup(client)
    drift(client)
    sim.control.fault("config_reject", match=f"{DRIVE_A}/Drive Bus ID")
    report = apply_plan(client, make_plan(backup.config, client.config_all()), save=True)
    assert report.partial and not report.ok
    assert report.applied == [f"{CARTRIDGE}/Fast Reset"]
    assert list(report.failed) == [f"{DRIVE_A}/Drive Bus ID"]
    assert "device holds 10" in report.failed[f"{DRIVE_A}/Drive Bus ID"]
    assert len(report.device_errors) == 1
    assert report.saved_to_flash is None
    assert sim.state.flash[CARTRIDGE]["Fast Reset"] == "Disabled"


def test_validate_plan_flags_values_the_device_would_refuse(client):
    desired = {DRIVE_A: {"Drive Bus ID": 42, "Drive Type": "1551", "Disk swap delay": "soon"}}
    plan = make_plan(desired, client.config_all())
    validate_plan(client, plan)
    assert len(plan.invalid) == 3
    assert any("42 is outside 8-11" in problem for problem in plan.invalid)
    assert any("'1551' is not one of the accepted values" in problem for problem in plan.invalid)
    assert any("'soon' is not a number" in problem for problem in plan.invalid)


def test_plan_lists_settings_another_model_does_not_have(make_sim, client_for):
    u64 = client_for(make_sim(model="u64e", firmware="3.16", unique_id="640064"))
    old = client_for(make_sim(firmware="3.11", unique_id="311311"))
    plan = make_plan(create_backup(u64).config, old.config_all())
    assert "U64 Specific Settings" in plan.missing
    assert f"{NETWORK}/FTP File Service" in plan.missing
    assert not plan.changes


@pytest.mark.parametrize("include_secrets", [False, True])
def test_backup_leaves_the_password_out_unless_asked(make_sim, client_for, include_secrets):
    client = client_for(make_sim(password="s3cret"))
    backup = create_backup(client, include_secrets=include_secrets)
    assert ("s3cret" in backup.dumps()) is include_secrets
    assert (backup.redacted == [f"{NETWORK}/Network Password"]) is not include_secrets
    assert backup.includes_secrets is include_secrets
    assert backup.device["model"] == "u2p"
