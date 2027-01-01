"""``u2pctl firmware`` and ``simctl`` as subprocesses: staging, guided upgrade, releases."""

from __future__ import annotations

import hashlib
import json

import pytest

from u2pctl.exceptions import ExitCode

REMOTE = "/Usb0/firmware/update_v3.16.u2p"


@pytest.fixture
def solo(make_sim, fleet_config):
    sim = make_sim(name="solo", unique_id="50105A")
    fleet_config(sim)
    return sim


@pytest.fixture
def fleet(make_sim, fleet_config):
    sims = {
        "alpha": make_sim(name="alpha", firmware="3.16", unique_id="AAAAAA"),
        "bravo": make_sim(name="bravo", firmware="3.14d", unique_id="BBBBBB"),
        "charlie": make_sim(name="charlie", model="u64e", firmware="3.15", unique_id="CCCCCC"),
    }
    fleet_config(*sims.values())
    return sims


def test_current_and_inspect(run_cli, solo, image_file, tmp_path):
    current = run_cli("firmware", "current", "--json", check=0).json()
    assert (current["model"], current["firmware_version"]) == ("u2p", "3.14d")
    assert run_cli("firmware", "current", check=0).stdout.strip() == "Ultimate II+ firmware 3.14d"

    image = image_file("3.16")
    inspected = run_cli("firmware", "inspect", image, "--model", "u2p", "--json", check=0).json()
    assert inspected["sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()
    assert (inspected["container"], inspected["valid"], inspected["compatible"]) == (
        "chunked",
        True,
        True,
    )
    assert len(inspected["chunks"]) == 1
    assert "chunked" in run_cli("firmware", "inspect", image, check=0).stdout
    other = run_cli("firmware", "inspect", image, "--model", "u64", "--json")
    assert other.returncode == ExitCode.INCOMPATIBLE
    assert other.json()["compatible"] is False and "takes .u64" in other.json()["reason"]

    made = run_cli(
        "simctl", "make-image", "3.17", "made/update.cfw", "--multi-target", "--json", check=0
    ).json()
    assert (
        made["synthetic"] is True and made["bytes"] == (tmp_path / "made/update.cfw").stat().st_size
    )
    family = run_cli("firmware", "inspect", "made/update.cfw", "--json", check=0).json()
    assert (family["container"], family["family"]) == ("multi-target", "Ultimate_NiosII")
    run_cli("simctl", "make-image", "3.17", "x.bin", "--model", "amiga", check=ExitCode.USAGE)


def test_stage_and_incompatible_image(run_cli, solo, image_file):
    image = image_file("3.16")
    planned = run_cli("firmware", "stage", image, "--dry-run", "--json", check=0).json()
    assert (planned["would"], planned["remote_dir"]) == ("stage", "/Usb0/firmware")
    assert not (solo.state.root / "Usb0" / "firmware").exists()

    staged = run_cli("firmware", "stage", image, "--json", check=0).json()
    assert staged["status"] == "STAGED" and staged["installed"] is False
    assert staged["remote_path"] == REMOTE
    assert staged["sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()
    assert (solo.state.root / "Usb0" / "firmware" / image.name).read_bytes() == image.read_bytes()
    assert solo.state.firmware == "3.14d"
    (status,) = run_cli("firmware", "status", "--json", check=0).json()
    assert (status["status"], status["remote_path"], status["installed_before"]) == (
        "STAGED",
        REMOTE,
        "3.14d",
    )
    run_cli("firmware", "stage", image, check=ExitCode.DEVICE_ERROR)
    elsewhere = run_cli(
        "firmware", "stage", image, "--stage-dir", "/Temp/fw", "--force", "--json", check=0
    ).json()
    assert elsewhere["remote_path"] == f"/Temp/fw/{image.name}"

    wrong = run_cli("firmware", "stage", image_file("3.16", "u64"), "--json")
    assert wrong.returncode == ExitCode.INCOMPATIBLE
    assert wrong.json()["error"]["type"] == "IncompatibleFirmwareError"
    assert not (solo.state.root / "Usb0" / "firmware" / "update_v3.16.u64").exists()
    (status,) = run_cli("firmware", "status", "--json", check=0).json()
    assert status["status"] == "INCOMPATIBLE" and "takes .u2p" in status["detail"]


def test_guided_upgrade_with_a_local_image(run_cli, solo, image_file, tmp_path):
    image = image_file("3.16")
    run_cli("config", "set", "Drive A Settings", "Drive Bus ID", "10", check=0)
    run_cli("config", "save", check=0)
    preview = run_cli(
        "firmware", "upgrade", "--version", "3.16", "--file", image, "--dry-run", "--json", check=0
    ).json()
    assert (preview["would"], preview["installed"], preview["target"]) == (
        "upgrade",
        "3.14d",
        "3.16",
    )
    assert not (tmp_path / "backups").exists()

    upgrade = run_cli(
        "firmware", "upgrade", "--version", "3.16", "--file", image, "--json", check=0
    ).json()
    assert upgrade["status"] == "AWAITING_MANUAL_UPDATE"
    assert (upgrade["remote_path"], upgrade["installed"]) == (REMOTE, False)
    assert len(upgrade["next_steps"]) == 5
    backup = tmp_path / upgrade["backup"]
    assert json.loads(backup.read_text())["device"]["firmware_version"] == "3.14d"
    assert solo.state.firmware == "3.14d" and solo.state.powered
    (status,) = run_cli("firmware", "status", "--json", check=0).json()
    assert (status["status"], status["target_version"]) == ("AWAITING_MANUAL_UPDATE", "3.16")

    early = run_cli("firmware", "verify", "--version", "3.16", "--json")
    assert early.returncode == ExitCode.VERIFY_FAILED
    assert "the device reports 3.14d" in early.stderr
    assert run_cli("firmware", "status", "--json", check=0).json()[0]["status"] == "FAILED"

    declined = run_cli("simctl", "complete-update", REMOTE, "--decline", "--json", check=0).json()
    assert declined == {"firmware": "3.14d", "flashed": False}
    run_cli("simctl", "complete-update", "/Usb0/firmware/absent.u2p", check=ExitCode.USAGE)
    done = run_cli("simctl", "complete-update", REMOTE, "--json", check=0).json()
    assert done == {"firmware": "3.16", "flashed": True}

    verified = run_cli("firmware", "verify", "--version", "3.16", "--json", check=0).json()
    assert (verified["status"], verified["expected"], verified["installed"]) == (
        "VERIFIED",
        "3.16",
        "3.16",
    )
    assert verified["config_changes_since_backup"] == []
    assert verified["settings_gone"] == []
    assert "VERIFIED" in run_cli("firmware", "verify", "--version", "3.16", check=0).stdout
    wrong = run_cli("firmware", "verify", "--version", "3.15", "--json")
    assert wrong.returncode == ExitCode.VERIFY_FAILED
    assert wrong.json()["error"]["type"] == "VerificationError"
    assert solo.state.current["Drive A Settings"]["Drive Bus ID"] == 10

    run_cli("config", "set", "Drive A Settings", "Drive Bus ID", "11", check=0)
    drifted = run_cli("firmware", "verify", "--version", "3.16", "--json", check=0).json()
    assert drifted["config_changes_since_backup"] == [
        {"setting": "Drive A Settings/Drive Bus ID", "before": 10, "now": 11}
    ]


def test_upgrade_that_installs_another_version_is_not_verified(run_cli, solo, image_file):
    image = image_file("3.16")
    run_cli("firmware", "upgrade", "--version", "3.16", "--file", image, check=0)
    run_cli(
        "simctl", "fault", "firmware_mismatch", "--param", "version=3.15", "--count", "1", check=0
    )
    assert run_cli("simctl", "state", "--json", check=0).json()["faults"][0]["params"] == {
        "version": 3.15
    }
    run_cli("simctl", "clear-faults", check=0)
    run_cli("simctl", "fault", "firmware_mismatch", "--param", 'version="3.15"', check=0)
    assert (
        run_cli("simctl", "complete-update", REMOTE, "--json", check=0).json()["firmware"] == "3.15"
    )
    failed = run_cli("firmware", "verify", "--version", "3.16", check=ExitCode.VERIFY_FAILED)
    assert "the device reports 3.15" in failed.stderr
    (status,) = run_cli("firmware", "status", "--json", check=0).json()
    assert (status["status"], status["detail"]) == ("FAILED", "device reports 3.15")
    run_cli("simctl", "fault", "gremlins", check=ExitCode.USAGE)
    assert "ftp_interrupt" in run_cli("simctl", "faults", check=0).stdout


def test_fleet_staging(run_cli, fleet, image_file):
    image = image_file("3.16")
    planned = run_cli("--all", "firmware", "stage", image, "--dry-run", "--json")
    assert planned.returncode == ExitCode.PARTIAL_FAILURE
    assert [(r["device"], r["status"], r["exit_code"]) for r in planned.json()["results"]] == [
        ("alpha", "ok", 0),
        ("bravo", "ok", 0),
        ("charlie", "failed", ExitCode.INCOMPATIBLE),
    ]
    assert all(not (sim.state.root / "Usb0" / "firmware").exists() for sim in fleet.values())
    assert [
        s["status"] for s in run_cli("--all", "firmware", "status", "--json", check=0).json()
    ] == [
        "UNKNOWN",
        "UNKNOWN",
        "UNKNOWN",
    ]

    run_cli("--all", "firmware", "stage", image, check=ExitCode.USAGE)
    upgrade = run_cli(
        "--all", "--yes", "firmware", "upgrade", "--version", "3.16", "--file", image, "--json"
    )
    assert upgrade.returncode == ExitCode.PARTIAL_FAILURE
    document = upgrade.json()
    assert document["summary"] == {"ok": 1, "failed": 1, "skipped": 1, "total": 3}
    assert [(r["device"], r["status"]) for r in document["results"]] == [
        ("alpha", "skipped"),
        ("bravo", "ok"),
        ("charlie", "failed"),
    ]
    assert document["results"][0]["error"] == "already on 3.16"
    assert document["results"][1]["data"]["status"] == "AWAITING_MANUAL_UPDATE"
    status = run_cli("--all", "firmware", "status", "--json", check=0).json()
    assert [(s["device"], s["status"]) for s in status] == [
        ("alpha", "UNKNOWN"),
        ("bravo", "AWAITING_MANUAL_UPDATE"),
        ("charlie", "UNKNOWN"),
    ]
    assert "AWAITING_MANUAL_UPDATE" in run_cli("--all", "firmware", "status", check=0).stdout

    run_cli("--device", "bravo", "simctl", "complete-update", REMOTE, check=0)
    verify = run_cli("--all", "firmware", "verify", "--version", "3.16", "--json")
    assert verify.returncode == ExitCode.PARTIAL_FAILURE
    assert [(r["device"], r["status"]) for r in verify.json()["results"]] == [
        ("alpha", "ok"),
        ("bravo", "ok"),
        ("charlie", "failed"),
    ]


def test_releases_check_download_and_offline_upgrade(run_cli, solo, release_site, tmp_path):
    env = {"U2PCTL_RELEASES_URL": release_site.url}
    cache = tmp_path / "cache"

    unreachable = run_cli("firmware", "releases", "--json")
    assert unreachable.returncode == 1 and "cannot fetch the release list" in unreachable.stderr
    uncached = run_cli("firmware", "releases", "--offline", env=env)
    assert uncached.returncode == 1 and "no cached release list" in uncached.stderr
    assert release_site.requests == []

    releases = run_cli("firmware", "releases", "--json", env=env, check=0).json()
    assert [(r["version"], r["archive"]) for r in releases] == [
        ("3.15", "ultimate_3.15.zip"),
        ("3.16", "ultimate_3.16.zip"),
    ]
    assert "ultimate_3.16.zip" in run_cli("firmware", "releases", "--offline", check=0).stdout

    check = run_cli("firmware", "check", "--json", env=env, check=0).json()
    assert (check["status"], check["installed"], check["latest"]) == (
        "UPDATE_AVAILABLE",
        "3.14d",
        "3.16",
    )
    assert run_cli("firmware", "check", "--exit-code", env=env).returncode == ExitCode.DIFFERENCES

    planned = run_cli("firmware", "download", "3.16", "--dry-run", "--json", env=env, check=0)
    assert planned.json()["archive"] == "ultimate_3.16.zip"
    assert not (cache / "archives").exists()
    dry = run_cli("firmware", "upgrade", "--version", "3.16", "--dry-run", "--json", env=env)
    assert dry.returncode == 0 and dry.json()["downloaded"] is False
    assert not (cache / "archives").exists()
    downloaded = run_cli("firmware", "download", "3.16", "--json", env=env, check=0).json()
    archive = cache / "archives" / "ultimate_3.16.zip"
    assert (downloaded["status"], downloaded["archive"]) == ("DOWNLOADED", str(archive))
    assert archive.read_bytes() == release_site.archives["ultimate_3.16.zip"]
    missing = run_cli("firmware", "download", "9.99", env=env)
    assert missing.returncode == 1 and "no official release" in missing.stderr

    release_site.stop()
    assert run_cli("firmware", "releases", env=env).returncode == 1
    offline = run_cli("firmware", "download", "3.16", "--offline", "--json", env=env, check=0)
    assert offline.json()["archive"] == str(archive)
    not_cached = run_cli("firmware", "download", "3.15", "--offline", env=env)
    assert not_cached.returncode == 1 and "not in the cache" in not_cached.stderr
    assert (
        run_cli("firmware", "check", "--offline", "--json", check=0).json()["status"]
        == "UPDATE_AVAILABLE"
    )

    upgrade = run_cli("firmware", "upgrade", "--version", "3.16", "--offline", "--json", check=0)
    assert upgrade.json()["status"] == "AWAITING_MANUAL_UPDATE"
    assert upgrade.json()["remote_path"] == REMOTE
    run_cli("simctl", "complete-update", REMOTE, check=0)
    assert run_cli("firmware", "verify", "--version", "3.16", "--json", check=0).json()[
        "status"
    ] == ("VERIFIED")
    assert (
        run_cli("firmware", "check", "--offline", "--exit-code", "--json", check=0).json()["status"]
        == "UP_TO_DATE"
    )
    skipped = run_cli("firmware", "upgrade", "--version", "3.16", "--offline", "--json", check=0)
    assert skipped.json() == {"device": "solo", "status": "skipped", "reason": "already on 3.16"}
    assert (
        "skipped: already on 3.16"
        in run_cli("firmware", "upgrade", "--version", "3.16", "--offline", check=0).stdout
    )
