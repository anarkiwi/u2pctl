"""Secret and device-specific settings, plans and applying them."""

from __future__ import annotations

import json

import pytest

from u2pctl import settings
from u2pctl.exceptions import ApiError
from u2pctl.settings import Change, Plan, apply_plan, make_plan, redact, validate_plan

ACTUAL = {
    "Drive A Settings": {"Drive": "Enabled", "Drive Bus ID": 8, "Drive Type": "1541"},
    "Network Settings": {"Host Name": "den", "Network Password": "old", "SNTP Enable": "Enabled"},
    "Ethernet Settings": {"Use DHCP": "Enabled"},
    "Tape Settings": {"Playback Rate": "PAL"},
}
DESIRED = {
    "Drive A Settings": {"Drive": "enabled", "Drive Bus ID": "10", "Drive Type": "1581", "Gone": 1},
    "Network Settings": {
        "Host Name": "attic",
        "Network Password": "new",
        "SNTP Enable": "Disabled",
    },
    "Ethernet Settings": {"Use DHCP": "Disabled"},
    "Modem Settings": {"Baud": 2400},
}


class FakeDevice:
    """Stands in for UltimateClient: a config tree with scriptable refusals."""

    def __init__(self, tree, *, refuse=(), errors=(), unreadable=()):
        self.tree = {c: dict(i) for c, i in tree.items()}
        self.refuse, self.errors, self.unreadable = set(refuse), list(errors), set(unreadable)
        self.calls: list[tuple] = []

    def config_apply(self, values):
        self.calls.append(("apply", {c: dict(i) for c, i in values.items()}))
        errors = list(self.errors)
        for category, items in values.items():
            for item, value in items.items():
                if f"{category}/{item}" in self.refuse:
                    errors.append(f"refused {item}")
                else:
                    self.tree[category][item] = value
        return errors

    def config_category(self, category):
        self.calls.append(("read", category))
        if category in self.unreadable:
            raise ApiError(500, ["flash busy"], f"read {category}")
        return dict(self.tree[category])

    def config_details(self, category):
        self.calls.append(("details", category))
        return {
            "Drive A Settings": {
                "Drive Bus ID": {"current": 8, "min": 8, "max": 11, "format": "%d", "default": 8},
                "Drive Type": {"current": "1541", "values": ["1541", "1571", "1581"]},
                "ROM": {"current": "1541.rom", "default": "1541.rom"},
            }
        }.get(category, {})

    def config_save_to_flash(self):
        self.calls.append(("save",))
        return ["Drive A Settings"]


@pytest.mark.parametrize(
    ("item", "secret"),
    [
        ("Network Password", True),
        ("WiFi Passphrase", True),
        ("Passkey", True),
        ("password", True),
        ("Shared Secret", True),
        ("PSK", True),
        ("WPA psk value", True),
        ("API Key", True),
        ("Host Name", False),
        ("Keyboard Layout", False),
        ("Kernal Shadow RAM", False),
        ("Bypass Filter", False),
        ("Monkey Mode", False),
    ],
)
def test_is_secret(item, secret):
    assert settings.is_secret(item) is secret


@pytest.mark.parametrize(
    ("category", "item", "specific"),
    [
        ("Ethernet Settings", "Static IP", True),
        ("WiFi settings", "Anything", True),
        ("Network Settings", "Host Name", True),
        ("network settings", "UNIQUE ID", True),
        ("Network Settings", "Network Password", True),
        ("Network Settings", "SNTP Enable", False),
        ("Drive A Settings", "Host Name", False),
    ],
)
def test_is_device_specific(category, item, specific):
    assert settings.is_device_specific(category, item) is specific


@pytest.mark.parametrize(
    ("left", "right", "same"),
    [
        (8, "8", True),
        ("Enabled", "ENABLED", True),
        ("1541", 1541, True),
        (8, 9, False),
        ("", 0, False),
    ],
)
def test_same_value(left, right, same):
    assert settings.same_value(left, right) is same


def test_redact_removes_secrets_and_names_them():
    clean, removed = redact(
        ACTUAL | {"Empty": {}, "WiFi settings": {"Passphrase": "x", "SSID": "y"}}
    )
    assert removed == ["Network Settings/Network Password", "WiFi settings/Passphrase"]
    assert clean["Network Settings"] == {"Host Name": "den", "SNTP Enable": "Enabled"}
    assert clean["WiFi settings"] == {"SSID": "y"} and clean["Empty"] == {}
    assert ACTUAL["Network Settings"]["Network Password"] == "old"
    assert "old" not in repr(clean)


def test_make_plan_sorts_every_setting_into_one_bucket():
    plan = make_plan(DESIRED, ACTUAL)
    assert plan.changes == [
        Change("Drive A Settings", "Drive Bus ID", 8, "10"),
        Change("Drive A Settings", "Drive Type", "1541", "1581"),
        Change("Network Settings", "SNTP Enable", "Enabled", "Disabled"),
    ]
    assert plan.changes[0].key == "Drive A Settings/Drive Bus ID"
    assert plan.unchanged == 1
    assert plan.missing == ["Drive A Settings/Gone", "Modem Settings"]
    assert plan.excluded == [
        "Network Settings/Host Name",
        "Network Settings/Network Password",
        "Ethernet Settings/Use DHCP",
    ]
    assert plan.only_on_device == ["Tape Settings/Playback Rate"]
    assert not plan.invalid


@pytest.mark.parametrize(
    ("kwargs", "changed", "excluded"),
    [
        (
            {"include_device_specific": True},
            {"Network Settings/Host Name", "Ethernet Settings/Use DHCP"},
            {"Network Settings/Network Password"},
        ),
        (
            {"include_secrets": True},
            set(),
            {
                "Network Settings/Host Name",
                "Network Settings/Network Password",
                "Ethernet Settings/Use DHCP",
            },
        ),
        (
            {"include_secrets": True, "include_device_specific": True},
            {
                "Network Settings/Host Name",
                "Network Settings/Network Password",
                "Ethernet Settings/Use DHCP",
            },
            set(),
        ),
    ],
)
def test_make_plan_include_flags(kwargs, changed, excluded):
    baseline = {c.key for c in make_plan(DESIRED, ACTUAL).changes}
    plan = make_plan(DESIRED, ACTUAL, **kwargs)
    assert {c.key for c in plan.changes} - baseline == changed
    assert set(plan.excluded) == excluded


def test_make_plan_category_filter_is_case_blind():
    plan = make_plan(DESIRED, ACTUAL, categories=["drive a settings", "MODEM SETTINGS"])
    assert {c.category for c in plan.changes} == {"Drive A Settings"}
    assert plan.missing == ["Drive A Settings/Gone", "Modem Settings"]
    assert not plan.excluded and not plan.only_on_device
    empty = make_plan(DESIRED, ACTUAL, categories=[])
    assert (empty.changes, empty.missing, empty.unchanged) == ([], [], 0)


def test_make_plan_identical_trees():
    plan = make_plan(ACTUAL, ACTUAL, include_secrets=True, include_device_specific=True)
    assert not plan.changes and plan.unchanged == sum(len(i) for i in ACTUAL.values())
    assert not plan.only_on_device and not plan.missing


@pytest.mark.parametrize(
    ("item", "desired", "problem"),
    [
        ("Drive Type", "1571", None),
        ("Drive Type", 1581, None),
        ("Drive Type", "1551", "'1551' is not one of the accepted values"),
        ("Drive Bus ID", 11, None),
        ("Drive Bus ID", "0x0A", None),
        ("Drive Bus ID", 12, "12 is outside 8-11"),
        ("Drive Bus ID", "7", "7 is outside 8-11"),
        ("Drive Bus ID", "nine", "'nine' is not a number"),
        ("ROM", "anything.rom", None),
        ("Unlisted", "x", None),
    ],
)
def test_validate_plan(item, desired, problem):
    device = FakeDevice(ACTUAL)
    plan = Plan(changes=[Change("Drive A Settings", item, None, desired)])
    validate_plan(device, plan)
    assert plan.invalid == ([f"Drive A Settings/{item}: {problem}"] if problem else [])


def test_validate_plan_asks_once_per_category():
    device = FakeDevice(ACTUAL)
    plan = Plan(
        changes=[
            Change("Network Settings", "SNTP Enable", "Enabled", "Disabled"),
            Change("Drive A Settings", "Drive Type", "1541", "bogus"),
            Change("Drive A Settings", "Drive Bus ID", 8, 99),
        ]
    )
    validate_plan(device, plan)
    assert device.calls == [("details", "Drive A Settings"), ("details", "Network Settings")]
    assert len(plan.invalid) == 2


def _plan():
    return Plan(
        changes=[
            Change("Drive A Settings", "Drive Bus ID", 8, "10"),
            Change("Drive A Settings", "Drive Type", "1541", "1581"),
            Change("Network Settings", "SNTP Enable", "Enabled", "disabled"),
        ]
    )


def test_apply_plan_sends_one_request_per_category_and_saves():
    device = FakeDevice(ACTUAL)
    report = apply_plan(device, _plan(), save=True)
    assert device.calls == [
        ("apply", {"Drive A Settings": {"Drive Bus ID": "10", "Drive Type": "1581"}}),
        ("read", "Drive A Settings"),
        ("apply", {"Network Settings": {"SNTP Enable": "disabled"}}),
        ("read", "Network Settings"),
        ("save",),
    ]
    assert report.applied == [
        "Drive A Settings/Drive Bus ID",
        "Drive A Settings/Drive Type",
        "Network Settings/SNTP Enable",
    ]
    assert (report.failed, report.device_errors) == ({}, [])
    assert (report.ok, report.partial) == (True, False)
    assert report.saved_to_flash == ["Drive A Settings"]


def test_apply_plan_does_not_save_unless_asked():
    device = FakeDevice(ACTUAL)
    report = apply_plan(device, _plan())
    assert report.ok and report.saved_to_flash is None
    assert ("save",) not in device.calls


def test_apply_plan_reports_partial_failure_and_skips_flash():
    device = FakeDevice(ACTUAL, refuse={"Drive A Settings/Drive Type"})
    report = apply_plan(device, _plan(), save=True)
    assert report.applied == ["Drive A Settings/Drive Bus ID", "Network Settings/SNTP Enable"]
    assert report.failed == {"Drive A Settings/Drive Type": "device holds '1541', wanted '1581'"}
    assert report.device_errors == ["refused Drive Type"]
    assert (report.ok, report.partial) == (False, True)
    assert report.saved_to_flash is None and ("save",) not in device.calls
    assert device.tree["Drive A Settings"]["Drive Bus ID"] == "10"


def test_apply_plan_device_error_alone_blocks_the_flash_save():
    device = FakeDevice(ACTUAL, errors=["Generic Error"])
    report = apply_plan(device, _plan(), save=True)
    assert len(report.applied) == 3 and not report.failed
    assert report.device_errors == ["Generic Error", "Generic Error"]
    assert not report.ok and report.partial and report.saved_to_flash is None


def test_apply_plan_total_failure_is_not_partial():
    device = FakeDevice(
        ACTUAL, refuse={"Network Settings/SNTP Enable"}, unreadable={"Drive A Settings"}
    )
    report = apply_plan(device, _plan(), save=True)
    assert not report.applied
    assert set(report.failed) == {
        "Drive A Settings/Drive Bus ID",
        "Drive A Settings/Drive Type",
        "Network Settings/SNTP Enable",
    }
    assert "could not read back" in report.failed["Drive A Settings/Drive Bus ID"]
    assert "flash busy" in report.failed["Drive A Settings/Drive Type"]
    assert (report.ok, report.partial) == (False, False)
    assert ("save",) not in device.calls


def test_apply_plan_through_the_real_client(recorder, reply):
    tree = {"Drive A Settings": {"Drive Bus ID": 8, "Drive Type": "1541"}}

    def device(request):
        if request.method == "POST":
            for category, items in json.loads(request.content).items():
                tree[category].update({k: v for k, v in items.items() if k != "Drive Type"})
            return reply(
                {"errors": ["Value '1599' is not a valid choice for item Drive Type"]}, 400
            )
        return reply(tree)

    rec = recorder(device)
    plan = make_plan({"Drive A Settings": {"Drive Bus ID": 9, "Drive Type": "1599"}}, tree)
    report = apply_plan(rec.client(), plan, save=True)
    assert report.applied == ["Drive A Settings/Drive Bus ID"]
    assert list(report.failed) == ["Drive A Settings/Drive Type"]
    assert report.device_errors == ["Value '1599' is not a valid choice for item Drive Type"]
    assert rec.lines == ["POST /v1/configs", "GET /v1/configs/Drive%20A%20Settings"]
