"""File transfer against the simulator's FTP server."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from u2pctl.exceptions import (
    ConfigurationError,
    DeviceUnreachableError,
    TransferError,
    VerificationError,
)

PAYLOAD = bytes(range(256)) * 300
AWKWARD_NAMES = [
    "my disk (side a).d64",
    "1+1=2.prg",
    "spiele für zwei — ünï.d64",
    "UPPER lower.TXT",
]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def ftp(client):
    with client.ftp() as session:
        yield session


@pytest.fixture
def local(tmp_path):
    path = tmp_path / "payload.bin"
    path.write_bytes(PAYLOAD)
    return path


def stored(sim, remote: str) -> Path:
    return sim.state.root.joinpath(*remote.strip("/").split("/"))


def leftovers(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.startswith("."))


def test_listing_root_and_storage(sim, ftp):
    assert [(e.name, e.is_dir) for e in ftp.listdir("/")] == [
        ("Flash", True),
        ("Temp", True),
        ("Usb0", True),
    ]
    assert ftp.listdir("/Usb0") == []
    stored(sim, "/Usb0/b.prg").write_bytes(b"12345")
    stored(sim, "/Usb0/a dir").mkdir()
    entries = ftp.listdir("/Usb0/")
    assert [(e.name, e.is_dir, e.size) for e in entries] == [
        ("a dir", True, 0),
        ("b.prg", False, 5),
    ]
    assert all(len(e.modified) == 14 and e.modified.isdigit() for e in entries)
    with pytest.raises(TransferError):
        ftp.listdir("/Usb0/missing")


def test_listing_falls_back_to_list_without_mlsd(sim, ftp, monkeypatch):
    stored(sim, "/Usb0/with space.prg").write_bytes(b"12345")
    stored(sim, "/Usb0/sub").mkdir()
    monkeypatch.setattr(ftp, "_mlsd", False)
    assert [(e.name, e.is_dir, e.size) for e in ftp.listdir("/Usb0")] == [
        ("sub", True, 0),
        ("with space.prg", False, 5),
    ]


def test_mkdir_nested_and_existing(sim, ftp):
    with pytest.raises(TransferError):
        ftp.mkdir("/Usb0/a/b/c")
    ftp.mkdir("/Usb0/a/b/c", parents=True)
    ftp.mkdir("/Usb0/a/b/c", parents=True)
    assert stored(sim, "/Usb0/a/b/c").is_dir()
    assert ftp.is_dir("/Usb0/a/b") and not ftp.is_dir("/Usb0/a/x") and ftp.is_dir("/")
    with pytest.raises(TransferError):
        ftp.mkdir("/Usb0/a")
    with pytest.raises(TransferError):
        ftp.mkdir("/NewDevice")
    assert [e.name for e in ftp.listdir("/")] == ["Flash", "Temp", "Usb0"]


def test_upload_verify_and_download(sim, ftp, local, tmp_path):
    ticks: list[int] = []
    digest = ftp.upload(local, "/Usb0/payload.bin", verify=True, progress=ticks.append)
    assert digest == sha256(PAYLOAD)
    assert sum(ticks) == len(PAYLOAD)
    assert stored(sim, "/Usb0/payload.bin").read_bytes() == PAYLOAD
    assert ftp.size("/Usb0/payload.bin") == len(PAYLOAD)
    assert ftp.size("/Usb0/absent.bin") is None
    assert ftp.checksum("/Usb0/payload.bin") == digest

    target = tmp_path / "out" / "copy.bin"
    ticks.clear()
    assert ftp.download("/Usb0/payload.bin", target, progress=ticks.append) == digest
    assert target.read_bytes() == PAYLOAD
    assert sum(ticks) == len(PAYLOAD)
    assert leftovers(target.parent) == []


@pytest.mark.parametrize("name", AWKWARD_NAMES)
def test_awkward_names_round_trip(sim, ftp, local, tmp_path, name):
    remote = f"/Usb0/{name}"
    ftp.upload(local, remote, verify=True)
    assert [e.name for e in ftp.listdir("/Usb0")] == [name]
    assert stored(sim, remote).read_bytes() == PAYLOAD
    ftp.download(remote, tmp_path / name)
    assert (tmp_path / name).read_bytes() == PAYLOAD
    ftp.rename(remote, f"/Usb0/renamed {name}")
    assert [e.name for e in ftp.listdir("/Usb0")] == [f"renamed {name}"]
    ftp.remove(f"/Usb0/renamed {name}")
    assert ftp.listdir("/Usb0") == []


def test_rename_delete_rmdir(sim, ftp, local):
    ftp.mkdir("/Usb0/dir")
    ftp.upload(local, "/Usb0/dir/one.bin")
    ftp.upload(local, "/Usb0/dir/two.bin")
    with pytest.raises(TransferError):
        ftp.rename("/Usb0/dir/one.bin", "/Usb0/dir/two.bin")
    with pytest.raises(TransferError):
        ftp.rename("/Usb0/dir/absent.bin", "/Usb0/dir/three.bin")
    ftp.rename("/Usb0/dir/one.bin", "/Temp/moved.bin")
    assert stored(sim, "/Temp/moved.bin").read_bytes() == PAYLOAD
    with pytest.raises(TransferError):
        ftp.rmdir("/Usb0/dir")
    with pytest.raises(TransferError):
        ftp.remove("/Usb0/dir")
    ftp.remove("/Usb0/dir/two.bin")
    with pytest.raises(TransferError):
        ftp.remove("/Usb0/dir/two.bin")
    ftp.rmdir("/Usb0/dir")
    assert ftp.listdir("/Usb0") == []
    with pytest.raises(TransferError):
        ftp.rmdir("/Usb0")
    assert stored(sim, "/Usb0").is_dir()


def test_overwrite_is_guarded_in_both_directions(sim, ftp, local, tmp_path):
    ftp.upload(local, "/Usb0/file.bin")
    newer = tmp_path / "newer.bin"
    newer.write_bytes(b"newer")
    with pytest.raises(TransferError, match="exists on the device"):
        ftp.upload(newer, "/Usb0/file.bin")
    assert stored(sim, "/Usb0/file.bin").read_bytes() == PAYLOAD
    ftp.upload(newer, "/Usb0/file.bin", overwrite=True, verify=True)
    assert stored(sim, "/Usb0/file.bin").read_bytes() == b"newer"

    with pytest.raises(TransferError, match="exists"):
        ftp.download("/Usb0/file.bin", local)
    assert local.read_bytes() == PAYLOAD
    ftp.download("/Usb0/file.bin", local, overwrite=True)
    assert local.read_bytes() == b"newer"


@pytest.mark.parametrize("remote", ["/file.bin", "/Usb0/no such dir/file.bin"])
def test_upload_to_an_unwritable_place_is_refused(sim, ftp, local, remote):
    with pytest.raises(TransferError):
        ftp.upload(local, remote)
    assert not stored(sim, remote).exists()


@pytest.mark.parametrize("path", ["/Usb0/../etc/passwd", "/Usb0/./x", "", "/Usb0/a\r\nDELE b"])
def test_unsafe_remote_paths_never_reach_the_device(ftp, local, tmp_path, path):
    for call in (
        lambda: ftp.listdir(path),
        lambda: ftp.upload(local, path),
        lambda: ftp.download(path, tmp_path / "x"),
        lambda: ftp.remove(path),
    ):
        with pytest.raises(ConfigurationError):
            call()
    assert not (tmp_path / "x").exists()


def tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture
def local_tree(tmp_path):
    root = tmp_path / "src tree"
    (root / "games" / "side b").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "top.prg").write_bytes(b"\x01\x08top")
    (root / "games" / "one+two.d64").write_bytes(PAYLOAD)
    (root / "games" / "side b" / "ünï code.txt").write_bytes(b"text")
    (root / "games" / "side b" / "zero.bin").write_bytes(b"")
    return root


def test_recursive_upload_then_download_is_identical(sim, ftp, local_tree, tmp_path):
    uploaded = ftp.upload_tree(local_tree, "/Usb0/mirror/deep", verify=True)
    assert uploaded == [
        "/Usb0/mirror/deep/top.prg",
        "/Usb0/mirror/deep/games/one+two.d64",
        "/Usb0/mirror/deep/games/side b/zero.bin",
        "/Usb0/mirror/deep/games/side b/ünï code.txt",
    ]
    assert tree(stored(sim, "/Usb0/mirror/deep")) == tree(local_tree)
    assert [(d, e.name) for d, e in ftp.walk("/Usb0/mirror")][:2] == [
        ("/Usb0/mirror", "deep"),
        ("/Usb0/mirror/deep", "empty"),
    ]

    before = set(tmp_path.rglob("*"))
    destination = tmp_path / "dst"
    written = ftp.download_tree("/Usb0/mirror/deep", destination)
    assert tree(destination) == tree(local_tree)
    assert {p.relative_to(destination.resolve()).as_posix() for p in written} == {
        name for name, data in tree(local_tree).items() if data is not None
    }
    created = set(tmp_path.rglob("*")) - before
    assert created and all(p.is_relative_to(destination) for p in created)

    with pytest.raises(TransferError, match="exists"):
        ftp.download_tree("/Usb0/mirror/deep", destination)
    with pytest.raises(TransferError, match="exists on the device"):
        ftp.upload_tree(local_tree, "/Usb0/mirror/deep")
    (local_tree / "top.prg").write_bytes(b"changed")
    ftp.upload_tree(local_tree, "/Usb0/mirror/deep", overwrite=True)
    ftp.download_tree("/Usb0/mirror/deep", destination, overwrite=True)
    assert (destination / "top.prg").read_bytes() == b"changed"


@pytest.mark.parametrize("fault", ["ftp_fail_transfer", "ftp_storage_full"])
def test_failed_store_raises_and_recovers(sim, ftp, local, fault):
    sim.control.fault(fault, match="STOR /Usb0/payload.bin", count=1)
    with pytest.raises(TransferError):
        ftp.upload(local, "/Usb0/payload.bin")
    assert not stored(sim, "/Usb0/payload.bin").exists()
    ftp.upload(local, "/Usb0/other.bin")
    ftp.upload(local, "/Usb0/payload.bin", verify=True)
    assert stored(sim, "/Usb0/payload.bin").read_bytes() == PAYLOAD


def test_failed_retrieve_leaves_no_partial_file(sim, ftp, tmp_path):
    stored(sim, "/Usb0/payload.bin").write_bytes(PAYLOAD)
    sim.control.fault("ftp_fail_transfer", match="RETR", count=1)
    target = tmp_path / "out" / "payload.bin"
    with pytest.raises(TransferError):
        ftp.download("/Usb0/payload.bin", target)
    assert not list(target.parent.iterdir())
    assert ftp.download("/Usb0/payload.bin", target) == sha256(PAYLOAD)


@pytest.mark.parametrize("direction", ["RETR", "STOR"])
def test_interrupted_transfer_fails_and_a_new_session_succeeds(
    sim, client, local, tmp_path, direction
):
    stored(sim, "/Usb0/remote.bin").write_bytes(PAYLOAD)
    sim.control.fault("ftp_interrupt", match=direction, count=1)
    target = tmp_path / "out" / "remote.bin"

    def transfer(session):
        if direction == "RETR":
            session.download("/Usb0/remote.bin", target)
        else:
            session.upload(local, "/Usb0/new.bin", verify=True)

    with pytest.raises((TransferError, DeviceUnreachableError)), client.ftp() as session:
        transfer(session)
    assert not target.exists() and not stored(sim, "/Usb0/new.bin").exists()
    assert not target.parent.exists() or not list(target.parent.iterdir())
    with client.ftp() as session:
        transfer(session)
    assert (target if direction == "RETR" else stored(sim, "/Usb0/new.bin")).read_bytes() == PAYLOAD


def test_storage_quota(make_sim, client_for, tmp_path):
    sim = make_sim(storage_limit=1000)
    small, large = tmp_path / "small.bin", tmp_path / "large.bin"
    small.write_bytes(bytes(600))
    large.write_bytes(bytes(2000))
    with client_for(sim).ftp() as ftp:
        with pytest.raises(TransferError):
            ftp.upload(large, "/Usb0/large.bin")
        ftp.upload(small, "/Usb0/small.bin", verify=True)
        with pytest.raises(TransferError):
            ftp.upload(small, "/Usb0/second.bin")
        ftp.remove("/Usb0/small.bin")
        ftp.upload(small, "/Usb0/second.bin")
        assert [e.name for e in ftp.listdir("/Usb0")] == ["second.bin"]


def test_corrupt_store_is_caught_only_by_verify(sim, ftp, local):
    sim.control.fault("ftp_corrupt_store", match="STOR")
    with pytest.raises(VerificationError, match="read back differs"):
        ftp.upload(local, "/Usb0/checked.bin", verify=True)
    digest = ftp.upload(local, "/Usb0/unchecked.bin")
    assert digest == sha256(PAYLOAD)
    assert ftp.checksum("/Usb0/unchecked.bin") != digest


def test_corrupt_read_changes_the_digest(sim, ftp, local, tmp_path):
    ftp.upload(local, "/Usb0/payload.bin")
    sim.control.fault("ftp_corrupt_read", match="RETR /Usb0/payload.bin", count=1)
    target = tmp_path / "copy.bin"
    assert ftp.download("/Usb0/payload.bin", target) != sha256(PAYLOAD)
    assert target.read_bytes() != PAYLOAD and len(target.read_bytes()) == len(PAYLOAD)
    assert ftp.download("/Usb0/payload.bin", target, overwrite=True) == sha256(PAYLOAD)
    sim.control.fault("ftp_corrupt_read", match="RETR /Usb0/second.bin")
    with pytest.raises(VerificationError):
        ftp.upload(local, "/Usb0/second.bin", verify=True)


def test_ftp_service_disabled_or_powered_off(sim, client):
    sim.state.current["Network Settings"]["FTP File Service"] = "Disabled"
    with pytest.raises(DeviceUnreachableError), client.ftp():
        pass
    sim.state.current["Network Settings"]["FTP File Service"] = "Enabled"
    with client.ftp() as ftp:
        sim.control.power("off")
        with pytest.raises((TransferError, DeviceUnreachableError)):
            ftp.listdir("/Usb0")
    with pytest.raises(DeviceUnreachableError), client.ftp():
        pass
