"""Global option hoisting, the CLI context and output streams."""

from __future__ import annotations

import io
import json
import sys

import pytest

from u2pctl.cli.common import App, hoist_global_options, planned
from u2pctl.exceptions import ConfigurationError
from u2pctl.models import DriveInfo, Model
from u2pctl.output import Output


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], []),
        (["info"], ["info"]),
        (
            ["config", "get", "--json", "--host", "h1", "Drive A Settings"],
            ["--json", "--host", "h1", "config", "get", "Drive A Settings"],
        ),
        (["info", "-j", "-q", "-y", "-v"], ["--json", "--quiet", "--yes", "--verbose", "info"]),
        (["info", "--host=h1", "--timeout=2"], ["--host=h1", "--timeout=2", "info"]),
        (["info", "--host"], ["--host", "info"]),
        (
            ["--device", "a", "files", "ls", "--device", "b", "--long", "/Usb0"],
            ["--device", "a", "--device", "b", "files", "ls", "--long", "/Usb0"],
        ),
        (["run", "--", "--json", "--host", "x"], ["run", "--", "--json", "--host", "x"]),
        (["--all", "run", "--dry-run", "--", "-q"], ["--all", "--dry-run", "run", "--", "-q"]),
        (["config", "--config", "--json", "show"], ["--config", "--json", "config", "show"]),
        (["files", "ls", "--hostile", "--jsonl"], ["files", "ls", "--hostile", "--jsonl"]),
        (["--no-color", "x", "--timeout", "3.5"], ["--no-color", "--timeout", "3.5", "x"]),
    ],
)
def test_hoist_global_options(argv, expected):
    original = list(argv)
    assert hoist_global_options(argv) == expected
    assert argv == original


def test_planned():
    assert planned("reset the machine", device="den") == {
        "dry_run": True,
        "would": "reset the machine",
        "device": "den",
    }


def test_json_mode_writes_only_json_to_stdout(capsys):
    out = Output(json_mode=True, no_color=True)
    out.info("connecting")
    out.warn("careful")
    out.error("broken")
    out.debug("hidden")
    out.emit({"drive": DriveInfo("a", True, 8), "model": Model.U2P}, render=lambda data: 1 / 0)
    with out.progress("upload", 10) as advance:
        advance(5)
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "drive": {
            "name": "a",
            "enabled": True,
            "bus_id": 8,
            "type": "",
            "rom": "",
            "image_file": "",
            "image_path": "",
            "last_error": "",
            "partitions": [],
        },
        "model": "u2p",
    }
    assert captured.err.splitlines() == ["connecting", "warning: careful", "error: broken"]


def test_human_mode_renders_and_keeps_diagnostics_on_stderr(capsys):
    out = Output(no_color=True, verbose=True)
    rendered = []
    out.emit({"a": 1}, render=rendered.append)
    out.emit("plain [text]")
    out.emit({"b": [1, 2]})
    out.table("Drives", ["name", "bus"], [["a", 8], ["b", None]])
    out.debug("detail")
    captured = capsys.readouterr()
    assert rendered == [{"a": 1}]
    assert "plain [text]" in captured.out
    assert json.loads(captured.out[captured.out.index("{") : captured.out.rindex("}") + 1]) == {
        "b": [1, 2]
    }
    assert "Drives" in captured.out and "name" in captured.out and "None" not in captured.out
    assert captured.err.strip() == "detail"


def test_quiet_mode_keeps_warnings_and_errors(capsys):
    out = Output(quiet=True, no_color=True)
    out.info("chatter")
    out.debug("detail")
    out.warn("careful")
    out.error("broken")
    with out.progress("upload", None) as advance:
        advance(1)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == ["warning: careful", "error: broken"]


def _app(tmp_path, **kwargs):
    config = tmp_path / "config.toml"
    config.write_text('[defaults]\ntimeout = 7\n[devices.den]\nhost = "den.lan"\n')
    return App(out=Output(json_mode=True), config_path=config, **kwargs)


def test_app_resolves_targets_and_timeout(tmp_path):
    app = _app(tmp_path)
    assert [e.host for e in app.targets()] == ["den.lan"]
    assert app.timeout_seconds == 7.0
    assert _app(tmp_path, timeout=0.5).timeout_seconds == 0.5
    assert [e.name for e in _app(tmp_path, hosts=["10.0.0.1"]).targets()] == ["10.0.0.1"]
    with pytest.raises(ConfigurationError, match="no saved device"):
        _app(tmp_path, devices=["nope"]).targets()


def test_confirm_refuses_without_a_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    with pytest.raises(ConfigurationError, match="Reset\\? Refusing without --yes"):
        _app(tmp_path).confirm("Reset?")
    _app(tmp_path, yes=True).confirm("Reset?")
    _app(tmp_path, dry_run=True).confirm("Reset?")
