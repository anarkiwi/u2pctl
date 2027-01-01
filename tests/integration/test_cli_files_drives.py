"""``u2pctl files``, ``drives``, ``machine`` and ``run`` as subprocesses."""

from __future__ import annotations

import hashlib
import threading

import pytest

from u2pctl.exceptions import ExitCode

PAYLOAD = bytes(range(256)) * 40


@pytest.fixture
def solo(make_sim, fleet_config):
    sim = make_sim(name="solo")
    fleet_config(sim)
    return sim


def names(listing: list[dict]) -> list[str]:
    return [entry["name"] + ("/" if entry["is_dir"] else "") for entry in listing]


def test_single_file_commands(run_cli, solo, tmp_path):
    local = tmp_path / "my game+1.prg"
    local.write_bytes(PAYLOAD)
    digest = hashlib.sha256(PAYLOAD).hexdigest()
    usb = solo.state.root / "Usb0"

    assert names(run_cli("files", "ls", "--json", check=0).json()) == ["Flash/", "Temp/", "Usb0/"]
    assert run_cli("files", "mkdir", "/Usb0/games/new", "--json", check=0).json() == {
        "created": "/Usb0/games/new"
    }
    flat = run_cli("files", "mkdir", "/Usb0/x/y", "--no-parents", check=ExitCode.DEVICE_ERROR)
    assert flat.stderr.startswith("error: ") and not (usb / "x").exists()

    planned = run_cli("files", "put", local, "/Usb0/games/", "--dry-run", "--json", check=0).json()
    assert planned["dry_run"] is True and not list(usb.rglob("*.prg"))
    put = run_cli("files", "put", local, "/Usb0/games/", "--verify", "--json", check=0).json()
    assert put == {"uploaded": ["/Usb0/games/my game+1.prg"], "sha256": digest, "verified": True}
    assert (usb / "games" / local.name).read_bytes() == PAYLOAD
    into_dir = run_cli("files", "put", local, "/Usb0/games/new", "--json", check=0).json()
    assert into_dir["uploaded"] == ["/Usb0/games/new/my game+1.prg"]
    clash = run_cli("files", "put", local, "/Usb0/games/", check=ExitCode.DEVICE_ERROR)
    assert "exists on the device" in clash.stderr
    run_cli("files", "put", local, "/Usb0/games/", "--force", check=0)
    run_cli("files", "put", tmp_path, "/Usb0/games/", check=ExitCode.USAGE)
    run_cli("files", "put", tmp_path / "absent.prg", "/Usb0/", check=ExitCode.USAGE)

    listing = run_cli("files", "ls", "/Usb0/games", "--json", check=0).json()
    assert names(listing) == ["my game+1.prg", "new/"]
    assert listing[0]["size"] == len(PAYLOAD)
    assert "my game+1.prg" in run_cli("files", "ls", "/Usb0/games", check=0).stdout
    run_cli("files", "ls", "/Usb0/absent", check=ExitCode.DEVICE_ERROR)
    run_cli("files", "ls", "/Usb0/../..", check=ExitCode.USAGE)

    got = run_cli("files", "get", "/Usb0/games/my game+1.prg", "copy.prg", "--json", check=0)
    assert got.json() == {"downloaded": ["copy.prg"], "sha256": digest}
    assert (tmp_path / "copy.prg").read_bytes() == PAYLOAD
    kept = run_cli("files", "get", "/Usb0/games/my game+1.prg", "copy.prg")
    assert kept.returncode == ExitCode.DEVICE_ERROR and "exists" in kept.stderr
    run_cli("files", "get", "/Usb0/games/my game+1.prg", "copy.prg", "--force", check=0)
    run_cli("files", "get", "/Usb0/games/absent.prg", "absent.prg", check=ExitCode.DEVICE_ERROR)
    assert not (tmp_path / "absent.prg").exists()

    moved = run_cli(
        "files", "mv", "/Usb0/games/my game+1.prg", "/Temp/moved.prg", "--json", check=0
    ).json()
    assert moved == {"renamed": "/Usb0/games/my game+1.prg", "to": "/Temp/moved.prg"}
    assert (solo.state.root / "Temp" / "moved.prg").read_bytes() == PAYLOAD

    refused = run_cli("files", "rm", "/Temp/moved.prg", check=ExitCode.USAGE)
    assert "Refusing without --yes" in refused.stderr
    assert (solo.state.root / "Temp" / "moved.prg").exists()
    assert run_cli("files", "rm", "/Temp/moved.prg", "--dry-run", "--json", check=0).json()[
        "dry_run"
    ]
    assert run_cli("files", "rm", "/Temp/moved.prg", "--yes", "--json", check=0).json() == {
        "removed": "/Temp/moved.prg"
    }
    run_cli("files", "rm", "/Temp/moved.prg", "--yes", check=ExitCode.DEVICE_ERROR)
    run_cli("files", "rm", "/Usb0/games", "--dir", "--yes", check=ExitCode.DEVICE_ERROR)
    run_cli("files", "rm", "/Usb0/games/new/my game+1.prg", "--yes", check=0)
    run_cli("files", "rm", "/Usb0/games/new", "--dir", "--yes", check=0)
    assert [p.name for p in (usb / "games").iterdir()] == []


def test_recursive_upload_and_download(run_cli, solo, tmp_path):
    source = tmp_path / "collection"
    (source / "demos" / "disk 2").mkdir(parents=True)
    files = {
        "readme.txt": b"hello",
        "demos/intro.prg": PAYLOAD,
        "demos/disk 2/part+two.d64": bytes(5000),
    }
    for name, data in files.items():
        (source / name).write_bytes(data)

    run_cli("files", "upload", source, "/Usb0/collection", check=ExitCode.USAGE)
    uploaded = run_cli(
        "files", "upload", "--recursive", source, "/Usb0/collection", "--verify", "--json", check=0
    ).json()
    assert uploaded == {
        "uploaded": [
            "/Usb0/collection/readme.txt",
            "/Usb0/collection/demos/intro.prg",
            "/Usb0/collection/demos/disk 2/part+two.d64",
        ],
        "verified": True,
    }
    remote = solo.state.root / "Usb0" / "collection"
    assert {
        p.relative_to(remote).as_posix(): p.read_bytes() for p in remote.rglob("*") if p.is_file()
    } == files

    downloaded = run_cli(
        "files", "download", "-r", "/Usb0/collection", "mirror", "--json", check=0
    ).json()
    mirror = tmp_path / "mirror"
    assert len(downloaded["downloaded"]) == 3
    assert {
        p.relative_to(mirror).as_posix(): p.read_bytes() for p in mirror.rglob("*") if p.is_file()
    } == files
    again = run_cli("files", "download", "-r", "/Usb0/collection", "mirror")
    assert again.returncode == ExitCode.DEVICE_ERROR
    run_cli("files", "download", "-r", "/Usb0/collection", "mirror", "--force", check=0)
    single = run_cli("files", "download", "/Usb0/collection/readme.txt", "--json", check=0).json()
    assert single["downloaded"] == ["readme.txt"]
    assert (tmp_path / "readme.txt").read_bytes() == b"hello"


def test_fleet_upload_needs_confirmation_and_reports_each_device(
    run_cli, make_sim, fleet_config, tmp_path
):
    sims = [make_sim(name=name, unique_id=name.upper() * 3) for name in ("aa", "bb")]
    fleet_config(*sims)
    local = tmp_path / "tool.prg"
    local.write_bytes(PAYLOAD)
    run_cli("--all", "files", "put", local, "/Usb0/", check=ExitCode.USAGE)
    assert not any((sim.state.root / "Usb0" / "tool.prg").exists() for sim in sims)
    sims[1].control.fault("ftp_storage_full", match="STOR")
    result = run_cli("--all", "--yes", "files", "put", local, "/Usb0/", "--json")
    assert result.returncode == ExitCode.PARTIAL_FAILURE
    assert [(r["device"], r["status"], r["error_type"]) for r in result.json()["results"]] == [
        ("aa", "ok", ""),
        ("bb", "failed", "TransferError"),
    ]
    assert (sims[0].state.root / "Usb0" / "tool.prg").read_bytes() == PAYLOAD
    fetched = run_cli("--all", "files", "get", "/Usb0/tool.prg", "--json")
    assert fetched.returncode == ExitCode.PARTIAL_FAILURE
    assert (tmp_path / "aa" / "tool.prg").read_bytes() == PAYLOAD
    assert not (tmp_path / "bb" / "tool.prg").exists()


def test_drive_commands(run_cli, solo, tmp_path):
    (solo.state.root / "Usb0" / "disk one.d64").write_bytes(bytes(174848))
    local = tmp_path / "local.d71"
    local.write_bytes(bytes(349696))

    listed = run_cli("drives", "list", "--json", check=0).json()
    assert [(d["name"], d["enabled"], d["bus_id"]) for d in listed] == [
        ("a", True, 8),
        ("b", False, 9),
        ("softiec", False, 11),
    ]
    dry = run_cli("drives", "mount", "a", "/Usb0/disk one.d64", "--dry-run", "--json", check=0)
    assert dry.json()["dry_run"] is True and solo.state.drives["a"].image_file == ""
    mounted = run_cli(
        "drives", "mount", "a", "/Usb0/disk one.d64", "--mode", "readonly", "--json", check=0
    ).json()
    assert mounted == {"done": "mount", "drive": "a", "image": "/Usb0/disk one.d64"}
    assert solo.state.drives["a"].image_file == "disk one.d64"
    assert "disk one.d64" in run_cli("drives", "list", check=0).stdout

    missing = run_cli("drives", "mount", "b", "/Usb0/absent.d64", "--json")
    assert missing.returncode == ExitCode.DEVICE_ERROR
    assert missing.json()["error"]["message"].endswith("Cannot open file")
    run_cli("drives", "mount", "z", "/Usb0/disk one.d64", check=ExitCode.USAGE)
    run_cli("drives", "mount", "a", "/Usb0/disk one.d64", "--type", "iso", check=ExitCode.USAGE)

    run_cli("drives", "on", "b", check=0)
    run_cli("drives", "mount", "b", local, "--upload", "--json", check=0)
    assert (solo.state.drives["b"].enabled, solo.state.drives["b"].image_file) == (
        True,
        "local.d71",
    )
    run_cli("drives", "mode", "b", "1571", check=0)
    run_cli("drives", "mode", "b", "1551", check=ExitCode.USAGE)
    run_cli("drives", "reset", "a", check=0)
    run_cli("drives", "unlink", "a", check=0)
    run_cli("drives", "eject", "a", "--json", check=0)
    run_cli("drives", "off", "b", check=0)
    state = solo.control.state()["drives"]
    assert (state["a"]["image_file"], state["b"]["enabled"], state["b"]["mode"]) == (
        "",
        False,
        "1571",
    )
    assert [e["event"] for e in solo.state.events] == [
        "mount",
        "drive_on",
        "mount",
        "drive_reset",
        "drive_unlink",
        "drive_remove",
        "drive_off",
    ]
    run_cli("drives", "eject", "softiec", check=ExitCode.DEVICE_ERROR)


def test_machine_and_run_commands(run_cli, solo, tmp_path):
    program = tmp_path / "local.prg"
    program.write_bytes(b"\x01\x08" + bytes(98))
    (solo.state.root / "Usb0" / "x.crt").write_bytes(bytes(300))

    run_cli("machine", "pause", "--json", check=0)
    assert solo.state.machine_state == "paused"
    assert run_cli("machine", "resume", "--json", check=0).json() == {"done": "resume"}
    assert solo.state.machine_state == "running"
    assert run_cli("machine", "reset", "--dry-run", "--json", check=0).json()["dry_run"] is True
    run_cli("machine", "reset", check=0)
    run_cli("machine", "reboot", check=0)
    run_cli("machine", "menu", check=0)
    unsupported = run_cli("machine", "poweroff", "--json", check=ExitCode.UNSUPPORTED)
    assert unsupported.json()["error"]["type"] == "UnsupportedOperationError"
    assert solo.state.powered

    uploaded = run_cli("run", program, "--json", check=0).json()
    assert uploaded == {"ran": str(program), "runner": "run_prg", "source": "upload"}
    remote = run_cli("run", "/Usb0/x.crt", "--json", check=0).json()
    assert remote == {"ran": "/Usb0/x.crt", "runner": "run_crt", "source": "device"}
    assert run_cli("run", program, "--load-only", "--json", check=0).json()["runner"] == "load_prg"
    assert run_cli("run", "/Usb0/x.crt", "--dry-run", "--json", check=0).json()["would"] == "run"
    run_cli("run", "/Usb0/absent.prg", check=ExitCode.DEVICE_ERROR)
    run_cli("run", "absent.prg", check=ExitCode.USAGE)
    run_cli("run", "/Usb0/notes.txt", check=ExitCode.USAGE)
    assert [e["event"] for e in solo.state.events] == [
        "machine_pause",
        "machine_resume",
        "machine_reset",
        "machine_reboot",
        "machine_menu_button",
        "run_prg",
        "run_crt",
        "load_prg",
    ]
    assert solo.state.events[5] == {
        "event": "run_prg",
        "file": "local.prg",
        "size": 100,
        "uploaded": True,
    }


def test_machine_reset_over_the_legacy_socket(run_cli, solo, monkeypatch):
    seen = threading.Event()
    record = solo.state.record

    def watch(kind, **detail):
        record(kind, **detail)
        if kind == "machine_reset":
            seen.set()

    monkeypatch.setattr(solo.state, "record", watch)
    assert run_cli("machine", "reset", "--legacy", "--json", check=0).json() == {"done": "reset"}
    assert seen.wait(10)
    assert solo.state.events == [{"event": "machine_reset", "size": 0, "via": "tcp"}]


def test_poweroff_on_an_ultimate_64(run_cli, make_sim, fleet_config):
    sim = make_sim(name="elite", model="u64e", firmware="3.16")
    fleet_config(sim)
    run_cli("machine", "poweroff", check=0)
    assert sim.state.powered is False
    run_cli("info", check=ExitCode.UNREACHABLE)
    assert run_cli("simctl", "power", "on", "--json", check=0).json() == {"power": "on"}
    assert run_cli("info", "--json", check=0).json()["model"] == "u64e"
