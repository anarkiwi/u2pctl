"""Firmware version parsing and ordering."""

from __future__ import annotations

import itertools

import pytest

from u2pctl.versions import FirmwareVersion


@pytest.mark.parametrize(
    ("text", "expected", "rendered"),
    [
        ("3.11", FirmwareVersion(3, 11), "3.11"),
        ("3.14d", FirmwareVersion(3, 14, "d"), "3.14d"),
        ("3.10j", FirmwareVersion(3, 10, "j"), "3.10j"),
        ("3.14D", FirmwareVersion(3, 14, "d"), "3.14d"),
        (" 3.9\n", FirmwareVersion(3, 9), "3.9"),
        ("3.0beta7", FirmwareVersion(3, 0, pre="beta", pre_number=7), "3.0beta7"),
        ("3.0rc", FirmwareVersion(3, 0, pre="rc"), "3.0rc"),
        (
            "v3.16-6-ga7c16e895",
            FirmwareVersion(3, 16, commits=6, commit_hash="a7c16e895"),
            "3.16-6-ga7c16e895",
        ),
        (
            "3.14d-12-gABCDEF0",
            FirmwareVersion(3, 14, "d", commits=12, commit_hash="abcdef0"),
            "3.14d-12-gabcdef0",
        ),
    ],
)
def test_parse(text, expected, rendered):
    parsed = FirmwareVersion.parse(text)
    assert vars(parsed) == vars(expected)
    assert str(parsed) == rendered
    assert FirmwareVersion.parse(rendered) == parsed


@pytest.mark.parametrize(
    "text",
    [
        "",
        "3",
        "3.",
        ".11",
        "3.x",
        "abc",
        "3.14dd",
        "3.14-6",
        "3.14 d",
        "3.14-6-gxyz",
        "3.1.4",
        "3.14d7",
    ],
)
def test_parse_rejects_garbage(text):
    with pytest.raises(ValueError, match="not an Ultimate firmware version"):
        FirmwareVersion.parse(text)
    assert FirmwareVersion.try_parse(text) is None


def test_ordering_follows_the_release_sequence():
    ordered = [
        "2.6k",
        "3.0alpha2",
        "3.0beta1",
        "3.0beta7",
        "3.0rc1",
        "3.0",
        "3.0a",
        "3.9",
        "3.10",
        "3.10a",
        "3.10j",
        "3.11",
        "3.14",
        "3.14d",
        "3.14d-2-gabc",
        "3.14e",
        "3.16",
        "v3.16-6-ga7c16e895",
        "v3.16-7-g0000000",
        "3.17",
    ]
    versions = [FirmwareVersion.parse(v) for v in ordered]
    assert sorted(versions[1::2] + versions[::2]) == versions
    for lower, higher in itertools.pairwise(versions):
        assert lower < higher
        assert higher > lower
        assert lower != higher


def test_release_drops_the_build_suffix():
    build = FirmwareVersion.parse("v3.14d-6-ga7c16e895")
    assert build.release == FirmwareVersion.parse("3.14d")
    assert build != build.release
    assert str(build.release) == "3.14d"
    assert FirmwareVersion.parse("3.0beta7").release == FirmwareVersion.parse("3.0beta7")


def test_equality_and_hash_ignore_the_commit_hash_only():
    one, other = FirmwareVersion.parse("3.16-6-gaaaa"), FirmwareVersion.parse("v3.16-6-gbbbb")
    assert one == other and hash(one) == hash(other)
    assert len({one, other, FirmwareVersion.parse("3.16")}) == 2


def test_comparison_with_other_types():
    version = FirmwareVersion.parse("3.11")
    assert version != "3.11"
    with pytest.raises(TypeError):
        assert version < "3.12"
