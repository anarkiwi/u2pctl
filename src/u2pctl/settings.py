"""Configuration trees: redaction, comparison, and applying one to a device.

The device has no transactions. Applying a tree sends one request per category; the
device keeps every value it accepts even when it refuses others, and nothing is written
to flash unless that is asked for. The report says exactly what happened.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from .client import ConfigTree, ConfigValue, UltimateClient
from .exceptions import ApiError

_SECRET = re.compile(r"pass(word|phrase|key)|secret|\bpsk\b|\bkey\b", re.IGNORECASE)

DEVICE_SPECIFIC_CATEGORIES = frozenset({"ethernet settings", "wifi settings"})
DEVICE_SPECIFIC_ITEMS = frozenset(
    {
        ("network settings", "host name"),
        ("network settings", "unique id"),
        ("network settings", "network password"),
    }
)


def is_secret(item: str) -> bool:
    return _SECRET.search(item) is not None


def is_device_specific(category: str, item: str) -> bool:
    """Settings that identify one device on the network and must not be cloned to another."""
    lowered = category.lower()
    return lowered in DEVICE_SPECIFIC_CATEGORIES or (lowered, item.lower()) in DEVICE_SPECIFIC_ITEMS


def same_value(left: Any, right: Any) -> bool:
    """The device stores numbers as integers and matches enumerations without case."""
    return str(left).casefold() == str(right).casefold()


def redact(tree: Mapping[str, Mapping[str, ConfigValue]]) -> tuple[ConfigTree, list[str]]:
    """Drop every secret. Returns the cleaned tree and the ``Category/Item`` names removed."""
    clean: ConfigTree = {}
    removed: list[str] = []
    for category, items in tree.items():
        clean[category] = {}
        for item, value in items.items():
            if is_secret(item):
                removed.append(f"{category}/{item}")
            else:
                clean[category][item] = value
    return clean, removed


@dataclass(frozen=True)
class Change:
    category: str
    item: str
    current: ConfigValue | None
    desired: ConfigValue

    @property
    def key(self) -> str:
        return f"{self.category}/{self.item}"


@dataclass
class Plan:
    """What applying a tree to a device would do."""

    changes: list[Change] = field(default_factory=list)
    unchanged: int = 0
    missing: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    only_on_device: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)


def make_plan(
    desired: Mapping[str, Mapping[str, ConfigValue]],
    actual: Mapping[str, Mapping[str, ConfigValue]],
    *,
    categories: Collection[str] | None = None,
    include_device_specific: bool = False,
    include_secrets: bool = False,
) -> Plan:
    """Compare a desired tree with a device's and decide what would be written.

    Settings the device does not have are listed as missing, never sent. Device-specific
    settings and secrets are excluded unless asked for.
    """
    wanted = {c.lower() for c in categories} if categories is not None else None
    plan = Plan()
    for category, items in desired.items():
        if wanted is not None and category.lower() not in wanted:
            continue
        if category not in actual:
            plan.missing.append(category)
            continue
        for item, value in items.items():
            key = f"{category}/{item}"
            if (not include_device_specific and is_device_specific(category, item)) or (
                not include_secrets and is_secret(item)
            ):
                plan.excluded.append(key)
            elif item not in actual[category]:
                plan.missing.append(key)
            elif same_value(actual[category][item], value):
                plan.unchanged += 1
            else:
                plan.changes.append(Change(category, item, actual[category][item], value))
    for category, items in actual.items():
        if wanted is not None and category.lower() not in wanted:
            continue
        for item in items:
            if item not in desired.get(category, {}):
                plan.only_on_device.append(f"{category}/{item}")
    return plan


def validate_plan(client: UltimateClient, plan: Plan) -> None:
    """Check each planned value against what the device says the item accepts."""
    for category in sorted({c.category for c in plan.changes}):
        details = client.config_details(category)
        for change in (c for c in plan.changes if c.category == category):
            detail = details.get(change.item, {})
            if "values" in detail:
                allowed = [str(v).casefold() for v in detail["values"]]
                if str(change.desired).casefold() not in allowed:
                    plan.invalid.append(
                        f"{change.key}: {change.desired!r} is not one of the accepted values"
                    )
            elif "min" in detail and "max" in detail:
                try:
                    number = int(str(change.desired), 0)
                except ValueError:
                    plan.invalid.append(f"{change.key}: {change.desired!r} is not a number")
                    continue
                if not detail["min"] <= number <= detail["max"]:
                    plan.invalid.append(
                        f"{change.key}: {number} is outside {detail['min']}-{detail['max']}"
                    )


@dataclass
class ApplyReport:
    """The outcome of applying a plan. ``failed`` maps ``Category/Item`` to the reason."""

    applied: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    device_errors: list[str] = field(default_factory=list)
    saved_to_flash: list[str] | None = None

    @property
    def ok(self) -> bool:
        return not self.failed and not self.device_errors

    @property
    def partial(self) -> bool:
        return bool(self.applied) and not self.ok


def apply_plan(client: UltimateClient, plan: Plan, *, save: bool = False) -> ApplyReport:
    """Send the planned changes, then read every one back to see whether it took.

    With ``save`` the result is written to flash, but only if every change was verified.
    """
    report = ApplyReport()
    by_category: dict[str, dict[str, ConfigValue]] = {}
    for change in plan.changes:
        by_category.setdefault(change.category, {})[change.item] = change.desired
    for category, items in by_category.items():
        report.device_errors.extend(client.config_apply({category: items}))
        try:
            now = client.config_category(category)
        except ApiError as exc:
            for item in items:
                report.failed[f"{category}/{item}"] = f"could not read back: {exc}"
            continue
        for item, desired in items.items():
            key = f"{category}/{item}"
            if same_value(now.get(item), desired):
                report.applied.append(key)
            else:
                report.failed[key] = f"device holds {now.get(item)!r}, wanted {desired!r}"
    if save and report.ok and plan.changes:
        report.saved_to_flash = client.config_save_to_flash()
    return report
