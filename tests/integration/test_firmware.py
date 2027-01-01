"""Staging synthetic update images, the simulated manual update and the release cache."""

from __future__ import annotations

import hashlib
import json

import pytest

from u2pctl.exceptions import (
    FirmwareError,
    IncompatibleFirmwareError,
    TransferError,
    VerificationError,
)
from u2pctl.firmware import (
    FirmwareStore,
    Status,
    check_device,
    git_blob_sha1,
    inspect_image,
    resolve_stage_dir,
    stage_image,
    verify_installed,
    wait_for_version,
)
from u2pctl.models import Model

STAGE_DIR = "/Usb0/firmware"
REMOTE = f"{STAGE_DIR}/update_v3.16.u2p"


def staged_files(sim) -> list[str]:
    return sorted(p.name for p in (sim.state.root / "Usb0").rglob("*") if p.is_file())


def test_stage_compatible_image(sim, client, image_file):
    image = image_file("3.16")
    ticks: list[int] = []
    remote, digest = stage_image(client, image, stage_dir=STAGE_DIR, progress=ticks.append)
    assert remote == REMOTE
    assert digest == hashlib.sha256(image.read_bytes()).hexdigest()
    assert (sim.state.root / "Usb0" / "firmware" / image.name).read_bytes() == image.read_bytes()
    assert sum(ticks) == image.stat().st_size
    assert client.info().firmware_version == "3.14d"
    assert sim.state.events == []

    with pytest.raises(TransferError, match="exists on the device"):
        stage_image(client, image, stage_dir=STAGE_DIR)
    assert stage_image(client, image, stage_dir=STAGE_DIR, overwrite=True) == (remote, digest)


@pytest.mark.parametrize(
    ("extension", "family", "message"),
    [
        ("u64", None, "takes .u2p"),
        ("u2l", None, "takes .u2p"),
        ("cfw", "U64MK1", "product family 'U64MK1'"),
        ("u2p", "Ultimate_NiosII", "multi-target image with extension .u2p"),
        ("u2r", None, "no header that can be validated"),
    ],
)
def test_incompatible_image_is_refused_before_any_transfer(
    sim, client, image_file, extension, family, message
):
    image = image_file("3.16", extension, family)
    with pytest.raises(IncompatibleFirmwareError, match=message):
        stage_image(client, image, stage_dir=STAGE_DIR)
    assert not (sim.state.root / "Usb0" / "firmware").exists()
    assert staged_files(sim) == []


@pytest.mark.parametrize("damage", ["truncated", "empty", "no_start_address"])
def test_damaged_image_is_refused(sim, client, image_file, damage):
    image = image_file("3.16")
    data = image.read_bytes()
    image.write_bytes(
        {
            "truncated": data[:-20],
            "empty": b"",
            "no_start_address": data[:8] + bytes(4) + data[12:],
        }[damage]
    )
    assert not inspect_image(image).valid
    with pytest.raises(IncompatibleFirmwareError, match="cannot be validated"):
        stage_image(client, image, stage_dir=STAGE_DIR)
    assert staged_files(sim) == []


@pytest.mark.parametrize(
    ("model", "extension", "family"),
    [
        ("u2p", "cfw", "Ultimate_NiosII"),
        ("u64e", "u64", None),
        ("u64e", "cfw", "U64MK1"),
        ("u2pl", "u2l", None),
    ],
)
def test_matching_images_are_staged_and_installable(
    make_sim, client_for, image_file, model, extension, family
):
    sim = make_sim(model=model, firmware="3.15")
    client = client_for(sim)
    image = image_file("3.16", extension, family)
    assert inspect_image(image).container == ("multi-target" if family else "chunked")
    remote, _ = stage_image(client, image, stage_dir=STAGE_DIR)
    assert sim.control.complete_update(remote)["firmware"] == "3.16"
    assert verify_installed(client, "3.16") == (True, "3.16")


def test_simulator_refuses_an_update_file_for_another_product(sim, image_file):
    wrong = image_file("3.16", "u64")
    (sim.state.root / "Usb0" / wrong.name).write_bytes(wrong.read_bytes())
    (sim.state.root / "Usb0" / "notes.u2p").write_bytes(b"not an image at all")
    with pytest.raises(ValueError, match="Not an update file for this product"):
        sim.control.complete_update(f"/Usb0/{wrong.name}")
    with pytest.raises(ValueError, match="refused the update"):
        sim.control.complete_update("/Usb0/notes.u2p")
    with pytest.raises(ValueError, match="FILE DOESN'T EXIST"):
        sim.control.complete_update("/Usb0/absent.u2p")
    with pytest.raises(ValueError, match="updater is not running"):
        sim.control.call("update-finish")
    assert sim.control.state()["firmware"] == "3.14d"
    assert sim.state.powered


def test_manual_update_then_verify(sim, client, image_file):
    client.config_set("Drive A Settings", "Drive Bus ID", 10)
    client.config_save_to_flash()
    client.config_set("Drive B Settings", "Drive Bus ID", 11)
    remote, _ = stage_image(client, image_file("3.16"), stage_dir=STAGE_DIR)
    assert verify_installed(client, "3.16") == (False, "3.14d")

    snapshot = sim.control.complete_update(remote)
    assert (snapshot["firmware"], snapshot["powered"], snapshot["updater_active"]) == (
        "3.16",
        True,
        False,
    )
    assert verify_installed(client, "3.16") == (True, "3.16")
    assert verify_installed(client, "v3.16") == (True, "3.16")
    assert verify_installed(client, "3.16a") == (False, "3.16")
    assert client.info().firmware_version == "3.16"
    assert client.info().ethernet_mac != ""
    assert client.config_category("Drive A Settings")["Drive Bus ID"] == 10
    assert client.config_category("Drive B Settings")["Drive Bus ID"] == 9
    assert [e["event"] for e in sim.state.events] == [
        "updater_started",
        "firmware_flashed",
        "power_on",
    ]
    with client.ftp() as ftp:
        assert ftp.size(remote) is not None


def test_declined_flash_leaves_the_version(sim, client, image_file):
    remote, _ = stage_image(client, image_file("3.16"), stage_dir=STAGE_DIR)
    assert sim.control.complete_update(remote, flash=False)["firmware"] == "3.14d"
    assert verify_installed(client, "3.16") == (False, "3.14d")
    assert "firmware_flashed" not in [e["event"] for e in sim.state.events]


def test_mismatching_result_is_reported(sim, client, image_file):
    remote, _ = stage_image(client, image_file("3.16"), stage_dir=STAGE_DIR)
    sim.control.fault("firmware_mismatch", version="3.15", count=1)
    sim.control.complete_update(remote)
    assert verify_installed(client, "3.16") == (False, "3.15")
    assert verify_installed(client, "3.15") == (True, "3.15")


def test_corrupted_staging_upload_is_detected(sim, client, image_file):
    image = image_file("3.16")
    sim.control.fault("ftp_corrupt_store", match="STOR", count=1)
    with pytest.raises(VerificationError, match="read back differs"):
        stage_image(client, image, stage_dir=STAGE_DIR)
    assert sim.state.firmware == "3.14d"
    assert sim.state.events == []
    with client.ftp() as ftp:
        assert ftp.listdir(STAGE_DIR) == []
    remote, digest = stage_image(client, image, stage_dir=STAGE_DIR)
    with client.ftp() as ftp:
        assert ftp.checksum(remote) == digest
    assert sim.control.complete_update(remote)["firmware"] == "3.16"


def test_wait_for_version_polls_through_the_update(sim, client, image_file):
    remote, _ = stage_image(client, image_file("3.16"), stage_dir=STAGE_DIR)
    steps = [
        lambda: sim.control.call("update-start", path=remote),
        lambda: None,
        lambda: sim.control.call("update-finish", flash=True),
    ]
    naps: list[float] = []
    ticks = iter(range(100))

    def nap(seconds: float) -> None:
        naps.append(seconds)
        steps[len(naps) - 1]()

    assert wait_for_version(
        client, "3.16", timeout=50, interval=7.0, sleep=nap, clock=lambda: next(ticks)
    ) == (True, "3.16")
    assert naps == [7.0, 7.0, 7.0]


def test_wait_for_version_gives_up_at_the_deadline(sim, client):
    naps: list[float] = []
    ticks = iter(range(0, 1000, 10))
    assert wait_for_version(
        client, "3.16", timeout=25, interval=2.0, sleep=naps.append, clock=lambda: next(ticks)
    ) == (False, "3.14d")
    assert naps == [2.0, 2.0]
    assert sim.state.request_count == 3


@pytest.fixture
def store(tmp_path, release_site):
    return FirmwareStore(tmp_path / "cache", url=release_site.url, timeout=5.0)


def test_release_flow_online_then_offline(sim, client, store, release_site):
    releases = store.releases()
    assert [(r.version, r.archive) for r in releases] == [
        ("3.15", "ultimate_3.15.zip"),
        ("3.16", "ultimate_3.16.zip"),
    ]
    assert all(r.covers(Model.U2P) and r.covers(Model.U64E) for r in releases)
    assert check_device("3.14d", Model.U2P, releases)["status"] is Status.UPDATE_AVAILABLE
    assert check_device("3.16", Model.U2P, releases)["status"] is Status.UP_TO_DATE

    release = store.find("3.16")
    ticks: list[int] = []
    archive = store.download(release, progress=ticks.append)
    assert archive == store.directory / "archives" / "ultimate_3.16.zip"
    assert archive.read_bytes() == release_site.archives["ultimate_3.16.zip"]
    assert sum(ticks) == release.size == archive.stat().st_size
    assert git_blob_sha1(archive) == release.blob_sha1
    manifest = json.loads((store.directory / "manifest.json").read_text())
    assert (
        manifest["ultimate_3.16.zip"]["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    )

    image = store.extract_image(archive, Model.U2P)
    assert image == store.directory / "images" / "ultimate_3.16" / "update_v3.16.u2p"
    remote, _ = stage_image(client, image, stage_dir=STAGE_DIR)
    sim.control.complete_update(remote)
    assert verify_installed(client, "3.16") == (True, "3.16")

    release_site.stop()
    with pytest.raises(FirmwareError, match="cannot fetch the release list"):
        store.releases()
    assert store.releases(offline=True) == releases
    cached = store.find("3.16", offline=True)
    assert store.download(cached, offline=True) == archive
    assert store.download(cached) == archive
    again = store.extract_image(archive, Model.U2P)
    assert stage_image(client, again, stage_dir=STAGE_DIR, overwrite=True)[0] == remote
    with pytest.raises(FirmwareError, match="not in the cache"):
        store.download(store.find("3.15", offline=True), offline=True)
    with pytest.raises(FirmwareError, match="no official release"):
        store.find("9.99", offline=True)


def test_offline_without_a_cache(store, release_site):
    with pytest.raises(FirmwareError, match="no cached release list"):
        store.releases(offline=True)
    assert release_site.requests == []


def test_listing_ignores_everything_unofficial(store, release_site):
    release_site.archives["u2plus_3.10a.zip"] = release_site.archive("3.10a")
    release_site.archives["notes.txt"] = b"hello"
    release_site.archives["ultimate_latest.zip"] = b"junk"
    release_site.archives["u64_recovery_1.22.zip"] = b"junk"
    releases = store.releases()
    assert [r.archive for r in releases] == [
        "u2plus_3.10a.zip",
        "ultimate_3.15.zip",
        "ultimate_3.16.zip",
    ]
    assert releases[0].models == ("u2p",)
    assert check_device("3.16", Model.U64E, releases[:1])["status"] is Status.UNKNOWN


@pytest.mark.parametrize(
    "override", [{"sha": "0" * 40}, {"size": 12}, {"download_url": ""}, {"download_url": "/404"}]
)
def test_download_that_does_not_match_the_listing_is_discarded(store, release_site, override):
    if override.get("download_url") == "/404":
        override = {"download_url": f"{release_site.base}/raw/absent.zip"}
    release_site.listing_overrides["ultimate_3.16.zip"] = override
    release = store.find("3.16")
    with pytest.raises((VerificationError, FirmwareError)):
        store.download(release)
    archives = store.directory / "archives"
    assert not archives.exists() or not list(archives.iterdir())
    assert not (store.directory / "manifest.json").exists()


def test_tampered_cache_is_detected(store):
    release = store.find("3.16")
    archive = store.download(release)
    archive.write_bytes(b"X" + archive.read_bytes()[1:])
    with pytest.raises(VerificationError, match="no longer matches"):
        store.download(release, offline=True)


def test_archive_member_selection(store, release_site, tmp_path):
    release_site.archives["ultimate_3.17.zip"] = release_site.archive(
        "3.17", {"extra/second.u2p": b"x", "update.u64": b"y"}
    )
    archive = store.download(store.find("3.17"))
    with pytest.raises(IncompatibleFirmwareError, match=r"several \.u2p images"):
        store.extract_image(archive, Model.U2P)
    with pytest.raises(IncompatibleFirmwareError, match=r"no \.u2l image"):
        store.extract_image(archive, Model.U2PL)
    with pytest.raises(IncompatibleFirmwareError, match="automatically"):
        store.extract_image(archive, Model.U2)
    assert store.extract_image(archive, Model.U64).read_bytes() == b"y"
    bogus = tmp_path / "ultimate_0.0.zip"
    bogus.write_bytes(b"not a zip")
    with pytest.raises(FirmwareError, match="not a zip archive"):
        store.extract_image(bogus, Model.U2P)


def test_stage_directory_is_detected_from_the_storage_listing(sim, client, image_file):
    remote, _digest = stage_image(client, image_file("3.16"))
    assert remote == "/Usb0/firmware/update_v3.16.u2p"
    with client.ftp() as ftp:
        assert resolve_stage_dir(ftp, "/Temp/staging") == "/Temp/staging"


@pytest.mark.parametrize(("extra", "removed", "count"), [(["SD"], [], "2"), ([], ["Usb0"], "0")])
def test_stage_directory_is_not_guessed(sim, client, image_file, extra, removed, count):
    for name in extra:
        (sim.state.root / name).mkdir()
    for name in removed:
        (sim.state.root / name).rmdir()
    with pytest.raises(FirmwareError, match=f"has {count} removable storage"):
        stage_image(client, image_file("3.16"))
    assert sim.state.events == []
