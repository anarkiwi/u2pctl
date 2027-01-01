"""The sync planner and its manifest, without a device."""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from u2pctl.exceptions import TransferError
from u2pctl.output import Output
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


def test_the_journal_is_replayed_up_to_a_torn_line(tmp_path):
    record = tmp_path / "m.json"
    record.write_text('{"files": {"kept": 1, "gone": 2}}')
    record.with_suffix(".journal").write_text('["gone", null]\n["new", 3]\n["torn", ')
    assert load_manifest(record) == {"kept": 1, "new": 3}


def test_a_meter_logs_lines_without_a_terminal(monkeypatch):
    monkeypatch.setattr("u2pctl.output.LOG_INTERVAL", 0)
    clock = iter(range(100))
    out = Output()
    out.stderr = Console(
        file=io.StringIO(), force_terminal=False, width=200, get_time=lambda: next(clock)
    )
    with out.counter("copy", 2, "files", 3000) as meter:
        meter.add_bytes(1000)
        meter.step()
        meter.step()
        meter.step()
    text = out.stderr.file.getvalue()
    assert "copy: 3/3 files" in text and "1.0 kB/3.0 kB" in text and "ETA" in text


@pytest.mark.parametrize("flag", ["quiet", "json_mode"])
def test_a_meter_is_silent_when_asked(flag, monkeypatch):
    monkeypatch.setattr("u2pctl.output.LOG_INTERVAL", 0)
    out = Output(**{flag: True})
    out.stderr = Console(file=io.StringIO())
    with out.counter("copy", None, "dirs") as meter:
        meter.step()
    assert out.stderr.file.getvalue() == ""
