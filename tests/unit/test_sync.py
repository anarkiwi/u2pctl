"""The sync planner and its manifest, without a device."""

from __future__ import annotations

import pytest

from u2pctl.exceptions import TransferError
from u2pctl.sync import _local_path, load_manifest, make_plan, manifest_path

LOCAL = {"same": [10, 111], "edited": [10, 222], "new": [5, 333]}
REMOTE = {"same": [10, "20260101000000"], "edited": [10, "20260101000000"], "gone": [7, "2026"]}
MANIFEST = {
    "same": {"sha256": "s", "local": [10, 111], "remote": [10, "20260101000000"]},
    "edited": {"sha256": "e", "local": [10, 200], "remote": [10, "20260101000000"]},
}


def test_push_plan():
    plan = make_plan(LOCAL, REMOTE, MANIFEST, push=True)
    assert (plan.transfer, plan.unchanged) == (["edited", "new"], ["same"])
    assert (plan.extra, plan.delete, plan.transfer_bytes) == (["gone"], [], 15)


def test_pull_plan_with_delete():
    plan = make_plan(LOCAL, REMOTE, MANIFEST, push=False, delete=True)
    assert (plan.transfer, plan.unchanged) == (["edited", "gone"], ["same"])
    assert (plan.extra, plan.delete, plan.transfer_bytes) == ([], ["new"], 17)


@pytest.mark.parametrize(
    ("remote", "manifest"),
    [
        ({"same": [10, "20270101000000"]}, MANIFEST),
        ({"same": [11, "20260101000000"]}, MANIFEST),
        ({"same": [10, "20260101000000"]}, {}),
        ({"same": [10, ""]}, {"same": {"local": [10, 111], "remote": [10, ""]}}),
    ],
)
def test_a_file_is_transferred_unless_both_sides_match_the_manifest(remote, manifest):
    assert make_plan({"same": [10, 111]}, remote, manifest, push=True).transfer == ["same"]


def test_manifests_are_kept_apart(tmp_path, monkeypatch):
    monkeypatch.setenv("U2PCTL_STATE_DIR", str(tmp_path))
    paths = {
        manifest_path("A", tmp_path / "x", "/Usb0/a"),
        manifest_path("B", tmp_path / "x", "/Usb0/a"),
        manifest_path("A", tmp_path / "y", "/Usb0/a"),
        manifest_path("A", tmp_path / "x", "/Usb0/b"),
    }
    assert len(paths) == 4 and all(p.parent == tmp_path / "sync" for p in paths)
    assert manifest_path("A", tmp_path / "x", "Usb0/a/") in paths


@pytest.mark.parametrize("content", [None, "{", "[]", '{"files": 3}'])
def test_unreadable_manifest_counts_as_empty(tmp_path, content):
    path = tmp_path / "m.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert load_manifest(path) == {}


@pytest.mark.parametrize("name", ["../escape", "a/../../b", "a/CON", "a//b"])
def test_remote_names_cannot_leave_the_local_root(tmp_path, name):
    with pytest.raises(TransferError):
        _local_path(tmp_path, name)
