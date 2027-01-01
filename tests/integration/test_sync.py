"""``u2pctl.sync`` and ``u2pctl files sync`` against a simulated device."""

from __future__ import annotations

import os

import pytest

from u2pctl.exceptions import ExitCode, TransferError
from u2pctl.simulator.ftp import FtpSession
from u2pctl.sync import (
    apply_plan,
    load_manifest,
    make_plan,
    manifest_path,
    scan_local,
    scan_remote,
)

REMOTE = "/Usb0/mirror"
SCAN = ["/Usb0", REMOTE, f"{REMOTE}/games", f"{REMOTE}/games/deep"]
FILES = {"a.prg": b"A" * 300, "games/disk 1.d64": b"D" * 5000, "games/deep/x+y.sid": b"S" * 70}


@pytest.fixture(name="tree")
def tree_fixture(tmp_path):
    root = tmp_path / "tree"
    for name, data in FILES.items():
        path = root.joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


@pytest.fixture(name="sync")
def sync_fixture(sim, client, tmp_path, monkeypatch):
    monkeypatch.setenv("U2PCTL_STATE_DIR", str(tmp_path / "state"))

    def run(local, *, push=True, delete=False, apply=True, verify=False, trust_size=False):
        record = manifest_path("sim", local, REMOTE)
        with client.ftp() as ftp:
            remote = scan_remote(ftp, REMOTE)
            plan = make_plan(
                scan_local(local), remote, load_manifest(record), push=push, delete=delete
            )
            report = (
                apply_plan(
                    ftp,
                    plan,
                    local,
                    REMOTE,
                    record,
                    remote=remote,
                    verify=verify,
                    trust_size=trust_size,
                )
                if apply
                else None
            )
        return plan, report

    return run


@pytest.fixture(name="listings")
def listings_fixture(monkeypatch):
    """Every directory the simulated server is asked to list, in order."""
    seen: list[str] = []
    original = FtpSession._listing

    def listing(session, argument, style):
        seen.append(argument)
        original(session, argument, style)

    monkeypatch.setattr(FtpSession, "_listing", listing)
    return seen


def stored(sim) -> dict[str, bytes]:
    root = sim.state.root / "Usb0" / "mirror"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def no_transfers(sim) -> None:
    sim.control.fault("ftp_fail_transfer", match="STOR")
    sim.control.fault("ftp_fail_transfer", match="RETR")


def test_push_sends_everything_once_then_nothing(sim, sync, tree):
    plan, report = sync(tree)
    assert plan.transfer == sorted(FILES) and plan.transfer_bytes == 5370
    assert report.transferred == sorted(FILES) and stored(sim) == FILES
    no_transfers(sim)
    plan, report = sync(tree)
    assert (plan.transfer, plan.unchanged) == ([], sorted(FILES))
    assert (report.transferred, report.adopted, report.deleted) == ([], [], [])


def test_push_sends_only_a_changed_file(sim, sync, tree):
    sync(tree)
    (tree / "a.prg").write_bytes(b"B" * 300)
    plan, report = sync(tree, verify=True)
    assert plan.transfer == ["a.prg"] == report.transferred
    assert stored(sim)["a.prg"] == b"B" * 300


def test_a_touched_but_identical_file_is_not_sent_again(sim, sync, tree):
    sync(tree)
    os.utime(tree / "a.prg", ns=(1, 1))
    no_transfers(sim)
    plan, report = sync(tree)
    assert plan.transfer == ["a.prg"] and report.adopted == ["a.prg"]
    assert sync(tree, apply=False)[0].transfer == []


def test_a_file_changed_on_the_device_is_sent_again(sim, sync, tree):
    sync(tree)
    target = sim.state.root / "Usb0" / "mirror" / "a.prg"
    target.write_bytes(b"Z" * 300)
    os.utime(target, (86400 * 400, 86400 * 400))
    plan, report = sync(tree)
    assert plan.transfer == ["a.prg"] == report.transferred
    assert stored(sim) == FILES


def test_identical_files_already_on_the_device_are_adopted_by_reading_back(sim, sync, tree):
    for name, data in FILES.items():
        path = (sim.state.root / "Usb0" / "mirror").joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"?" * len(data) if name == "a.prg" else data)
    sim.control.fault("ftp_fail_transfer", match="STOR games")
    plan, report = sync(tree)
    assert plan.transfer == sorted(FILES)
    assert report.transferred == ["a.prg"]
    assert report.adopted == ["games/deep/x+y.sid", "games/disk 1.d64"]
    assert stored(sim) == FILES and sync(tree, apply=False)[0].transfer == []


def test_trust_size_records_equal_sized_files_without_reading_them(sim, sync, tree, tmp_path):
    sync(tree)
    copy = tmp_path / "copy"
    for name, data in FILES.items():
        path = copy.joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if name != "a.prg" else data + b"!")
    sim.control.fault("ftp_fail_transfer", match="RETR")
    plan, report = sync(copy, trust_size=True)
    assert plan.transfer == sorted(FILES)
    assert report.adopted == ["games/deep/x+y.sid", "games/disk 1.d64"]
    assert report.transferred == ["a.prg"] and stored(sim)["a.prg"] == FILES["a.prg"] + b"!"
    assert sync(copy, apply=False)[0].transfer == []


def test_trust_size_on_pull_keeps_equal_sized_local_files(sim, sync, tree, tmp_path):
    sync(tree)
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "a.prg").write_bytes(b"L" * 300)
    sim.control.fault("ftp_fail_transfer", match="a.prg")
    _plan, report = sync(copy, push=False, trust_size=True)
    assert report.adopted == ["a.prg"] and (copy / "a.prg").read_bytes() == b"L" * 300
    assert report.transferred == ["games/deep/x+y.sid", "games/disk 1.d64"]


def test_files_only_on_the_device_are_kept_unless_delete_is_asked(sim, sync, tree):
    sync(tree)
    (tree / "a.prg").unlink()
    plan, report = sync(tree)
    assert (plan.extra, plan.delete, report.deleted) == (["a.prg"], [], [])
    assert "a.prg" in stored(sim)
    plan, report = sync(tree, delete=True)
    assert plan.delete == ["a.prg"] == report.deleted
    assert sorted(stored(sim)) == ["games/deep/x+y.sid", "games/disk 1.d64"]


def test_an_interrupted_push_resumes_with_the_remaining_files(sim, sync, tree):
    sim.control.fault("ftp_fail_transfer", match="disk 1.d64", count=1)
    with pytest.raises(TransferError):
        sync(tree)
    assert sorted(stored(sim)) == ["a.prg", "games/deep/x+y.sid"]
    plan, report = sync(tree)
    assert plan.transfer == ["games/disk 1.d64"] == report.transferred
    assert stored(sim) == FILES


def test_pull_mirrors_the_device_and_then_moves_nothing(sim, sync, tree, tmp_path):
    sync(tree)
    copy = tmp_path / "copy"
    plan, report = sync(copy, push=False)
    assert report.transferred == sorted(FILES) == plan.transfer
    assert {n: copy.joinpath(*n.split("/")).read_bytes() for n in FILES} == FILES
    no_transfers(sim)
    assert sync(copy, push=False)[0].transfer == []


def test_pull_fetches_a_changed_file_and_deletes_local_orphans_on_request(
    sim, sync, tree, tmp_path
):
    sync(tree)
    copy = tmp_path / "copy"
    sync(copy, push=False)
    target = sim.state.root / "Usb0" / "mirror" / "a.prg"
    target.write_bytes(b"NEW")
    os.utime(target, (86400 * 400, 86400 * 400))
    (copy / "stray.txt").write_text("local only")
    plan, _report = sync(copy, push=False)
    assert (plan.transfer, plan.extra) == (["a.prg"], ["stray.txt"])
    assert (copy / "a.prg").read_bytes() == b"NEW" and (copy / "stray.txt").exists()
    _plan, report = sync(copy, push=False, delete=True)
    assert report.deleted == ["stray.txt"] and not (copy / "stray.txt").exists()


def test_syncing_a_missing_remote_directory_plans_everything(sync, tree):
    plan, _ = sync(tree, apply=False)
    assert plan.transfer == sorted(FILES) and plan.unchanged == []


def test_cli_sync(run_cli, make_sim, fleet_config, tree):
    sim = make_sim(name="solo")
    fleet_config(sim)
    dry = run_cli("files", "sync", tree, REMOTE, "--dry-run", "--json", check=0).json()
    assert dry["transfer"] == sorted(FILES) and dry["dry_run"] is True
    assert not (sim.state.root / "Usb0" / "mirror").exists()
    first = run_cli("files", "sync", tree, REMOTE, "--json", check=0).json()
    assert first["transferred"] == sorted(FILES) and stored(sim) == FILES
    again = run_cli("files", "sync", tree, REMOTE, "--json", check=0).json()
    assert (again["transfer"], again["unchanged"]) == ([], 3)
    (tree / "a.prg").unlink()
    refused = run_cli("files", "sync", tree, REMOTE, "--delete", check=ExitCode.USAGE)
    assert "--yes" in refused.stderr and "a.prg" in stored(sim)
    gone = run_cli("files", "sync", tree, REMOTE, "--delete", "--yes", "--json", check=0).json()
    assert gone["deleted"] == ["a.prg"] and "a.prg" not in stored(sim)
    pulled = run_cli("files", "sync", "copy", REMOTE, "--pull", "--json", check=0).json()
    assert pulled["direction"] == "pull" and len(pulled["transferred"]) == 2
    missing = run_cli("files", "sync", "no-such-dir", REMOTE, check=ExitCode.USAGE)
    assert "not a directory" in missing.stderr


def test_each_directory_is_listed_once_to_scan_and_once_if_written(sim, sync, tree, listings):
    sync(tree)
    assert sorted(listings) == sorted(["/Usb0", "/", *SCAN[1:]])
    listings.clear()
    sync(tree)
    assert listings == SCAN
    listings.clear()
    (tree / "games" / "disk 1.d64").write_bytes(b"E" * 5000)
    sync(tree)
    assert listings == [*SCAN, f"{REMOTE}/games"]


def test_pull_lists_only_for_the_scan(sim, sync, tree, tmp_path, listings):
    sync(tree)
    listings.clear()
    sync(tmp_path / "copy", push=False)
    assert listings == SCAN


def test_cli_sync_scans_once(run_cli, make_sim, fleet_config, tree, listings):
    fleet_config(make_sim(name="solo"))
    run_cli("files", "sync", tree, REMOTE, "--json", check=0)
    listings.clear()
    again = run_cli("files", "sync", tree, REMOTE, check=0)
    assert listings == SCAN
    assert "4/3 dirs" not in again.stderr and "3/3 dirs" in again.stderr


def test_mkdir_asks_about_each_directory_once(client, listings):
    with client.ftp() as ftp:
        ftp.mkdir("/Usb0/a/b/c", parents=True)
        assert listings == ["/"]
        ftp.mkdir("/Usb0/a/b/c", parents=True)
        ftp.mkdir("/Usb0/a/b/d", parents=True)
        assert listings == ["/"]
    with client.ftp() as ftp:
        listings.clear()
        ftp.mkdir("/Usb0/a/b/c", parents=True)
        ftp.mkdir("/Usb0/a/b/d", parents=True)
        assert listings == ["/", "/Usb0", "/Usb0/a", "/Usb0/a/b"]
        ftp.rmdir("/Usb0/a/b/d")
        ftp.mkdir("/Usb0/a/b/d", parents=True)
        assert ftp.is_dir("/Usb0/a/b/d")


def test_mkdir_over_a_file_fails(sim, client):
    (sim.state.root / "Usb0" / "f").write_bytes(b"x")
    with client.ftp() as ftp, pytest.raises(TransferError):
        ftp.mkdir("/Usb0/f", parents=True)


@pytest.mark.parametrize("error", [KeyboardInterrupt, TransferError])
def test_finished_files_are_recorded_while_the_run_goes_on(client, sync, tree, listings, error):
    record = manifest_path("sim", tree, REMOTE)
    during: list[str] = []

    def file_done():
        during[:] = sorted(load_manifest(record))
        if during:
            raise error("stop")

    with client.ftp() as ftp:
        remote = scan_remote(ftp, REMOTE)
        plan = make_plan(scan_local(tree), remote, {}, push=True)
        with pytest.raises(error):
            apply_plan(ftp, plan, tree, REMOTE, record, remote=remote, file_done=file_done)
    assert during == ["a.prg"]
    done = ["a.prg", "games/deep/x+y.sid"]
    kept = done if error is TransferError else ["a.prg"]
    assert sorted(load_manifest(record)) == kept
    assert not record.with_suffix(".journal").exists()
    plan, report = sync(tree)
    assert plan.transfer == sorted(set(FILES) - set(kept))
    assert sorted(report.adopted + report.transferred) == plan.transfer
    assert sync(tree, apply=False)[0].transfer == []
