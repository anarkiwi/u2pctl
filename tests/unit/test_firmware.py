"""Update image inspection, the release cache and upgrade tracking."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import zipfile

import httpx
import pytest

from u2pctl import firmware
from u2pctl.exceptions import (
    DeviceUnreachableError,
    FirmwareError,
    IncompatibleFirmwareError,
    VerificationError,
)
from u2pctl.firmware import (
    FirmwareStore,
    Release,
    Status,
    UpgradeState,
    check_compatibility,
    check_device,
    inspect_image,
    parse_listing,
    safe_member,
)
from u2pctl.models import DeviceInfo, Model
from u2pctl.simulator.images import LOAD_ADDRESS, build_image

LISTING_URL = "https://releases.test/contents/"
IMAGE = build_image("3.16")
MAGIC = bytes.fromhex("dead1541")


def _image(tmp_path, name, data=IMAGE):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _multi(family="", product="", body=IMAGE):
    return MAGIC + family.encode().ljust(16, b"\0") + product.encode().ljust(16, b"\0") + body


def _zip(members, compression=zipfile.ZIP_DEFLATED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as bundle:
        for name, data in members.items():
            bundle.writestr(zipfile.ZipInfo(name), data, compression)
    return buffer.getvalue()


def _blob_sha1(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _entry(name, data=b"", **changes):
    return {
        "type": "file",
        "name": name,
        "size": len(data),
        "sha": _blob_sha1(data),
        "download_url": f"https://releases.test/dl/{name}",
        **changes,
    }


ARCHIVE = _zip({"readme.txt": b"notes", "update/ultimate.u2p": IMAGE, "ultimate.u64": IMAGE})
CORRUPT = bytes([ARCHIVE[0] ^ 0xFF]) + ARCHIVE[1:]
LISTING = [
    _entry("ultimate_3.16.zip", ARCHIVE),
    _entry("u2plus_3.9.zip", b"old"),
    _entry("u2pl_3.11a.zip", b"riscv"),
    _entry("1541u2_3.7.zip", b"classic"),
    _entry("latest_unofficial_u2p.zip"),
    _entry("u64_137.zip"),
    _entry("ultimate_3.x.zip"),
    _entry("ultimate_3.16.zip.sig"),
    _entry("changes_3.16.txt"),
    _entry("ultimate_9.9.zip", type="dir"),
    "README.md",
    None,
]


class Upstream:
    """The release repository, served through a mock transport."""

    def __init__(self, files=None, listing=None):
        self.files = {"ultimate_3.16.zip": ARCHIVE} if files is None else files
        self.listing = LISTING if listing is None else listing
        self.requests: list[httpx.Request] = []
        self.failure: Exception | None = None

    def __call__(self, request):
        self.requests.append(request)
        if self.failure:
            raise self.failure
        if str(request.url) == LISTING_URL:
            if isinstance(self.listing, bytes):
                return httpx.Response(200, content=self.listing)
            return httpx.Response(200, json=self.listing)
        name = request.url.path.rsplit("/", 1)[-1]
        if name in self.files:
            return httpx.Response(200, content=self.files[name])
        return httpx.Response(404, json={"message": "Not Found"})

    def store(self, directory):
        return FirmwareStore(directory, url=LISTING_URL, transport=httpx.MockTransport(self))


@pytest.fixture(name="upstream")
def upstream_fixture():
    return Upstream()


@pytest.fixture(name="store")
def store_fixture(upstream, tmp_path):
    return upstream.store(tmp_path / "cache")


class FakeClient:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.polls = 0

    def info(self):
        self.polls += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return DeviceInfo(product="Ultimate II+", firmware_version=answer)


@pytest.mark.parametrize(
    ("data", "sha1"),
    [
        (b"", "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"),
        (b"hello\n", "ce013625030ba8dba906f756967f9e9ca394464a"),
    ],
)
def test_git_blob_sha1_matches_git(tmp_path, data, sha1):
    assert firmware.git_blob_sha1(_image(tmp_path, "blob", data)) == sha1


def test_inspect_chunked_image(tmp_path):
    info = inspect_image(_image(tmp_path, "Update.U2P"))
    assert info.valid and not info.problems
    assert (info.extension, info.container, info.family, info.size) == (
        "u2p",
        "chunked",
        "",
        len(IMAGE),
    )
    assert info.sha256 == hashlib.sha256(IMAGE).hexdigest()
    assert [(c.load_address, c.start_address) for c in info.chunks] == [
        (LOAD_ADDRESS, LOAD_ADDRESS)
    ]
    assert info.chunks[0].length == len(IMAGE) - 12


def test_inspect_image_with_several_chunks(tmp_path):
    data = (
        struct.pack("<III", 0x1000, 4, 0) + b"abcd" + struct.pack("<III", 0x2000, 2, 0x2000) + b"ef"
    )
    info = inspect_image(_image(tmp_path, "two.u64", data))
    assert info.valid
    assert [(c.load_address, c.length, c.start_address) for c in info.chunks] == [
        (0x1000, 4, 0),
        (0x2000, 2, 0x2000),
    ]


def test_inspect_multi_target_image(tmp_path):
    info = inspect_image(_image(tmp_path, "all.cfw", _multi("Ultimate_NiosII", "Ultimate II+")))
    assert info.valid
    assert (info.container, info.family, info.product_name) == (
        "multi-target",
        "Ultimate_NiosII",
        "Ultimate II+",
    )
    assert len(info.chunks) == 1
    assert (
        inspect_image(_image(tmp_path, "sim.cfw", build_image("3.16", family="U64MK2"))).family
        == "U64MK2"
    )


@pytest.mark.parametrize(
    ("name", "data", "problem"),
    [
        ("cut.u2p", IMAGE[:-10], "claims 295 bytes, 285 remain"),
        ("tail.u2p", IMAGE + b"abc", "3 stray bytes after the last chunk"),
        ("short.u2p", b"\x01\x02\x03", "3 stray bytes"),
        ("junk.u2p", bytes(range(256)) * 4, "claims"),
        (
            "huge.u2p",
            struct.pack("<III", 0, 0xFFFFFFFF, 1) + b"x",
            "claims 4294967295 bytes, 1 remain",
        ),
        ("zero.u2p", struct.pack("<III", 0, 0, 1), "claims 0 bytes"),
        ("empty.u2p", b"", "no chunks"),
        (
            "nostart.u2p",
            struct.pack("<III", 0x1000, 2, 0) + b"ab",
            "no chunk gives a start address",
        ),
        ("plain.cfw", IMAGE, ".cfw file without the multi-target header"),
        ("multi.u2p", _multi("Ultimate_NiosII"), "multi-target image with extension .u2p"),
        ("stub.cfw", MAGIC + b"Ultimate", "truncated multi-target header"),
        ("bare.cfw", _multi("Ultimate_NiosII", body=b""), "no chunks"),
        ("raw.u2u", IMAGE, ".u2u images have no header that can be validated"),
        ("raw.U2R", b"\x00" * 64, ".u2r images have no header"),
    ],
)
def test_inspect_image_reports_problems(tmp_path, name, data, problem):
    info = inspect_image(_image(tmp_path, name, data))
    assert not info.valid
    assert any(problem in p for p in info.problems), info.problems
    with pytest.raises(IncompatibleFirmwareError, match="cannot be validated"):
        check_compatibility(info, Model.U2P)


def test_raw_images_are_labelled(tmp_path):
    info = inspect_image(_image(tmp_path, "raw.u2u"))
    assert (info.container, info.chunks) == ("raw", [])


def test_inspect_image_refuses_to_read_oversized_files(tmp_path, monkeypatch):
    monkeypatch.setattr(firmware, "MAX_IMAGE_SIZE", len(IMAGE) - 1)
    info = inspect_image(_image(tmp_path, "big.u2p"))
    assert not info.chunks and "larger than any update image" in info.problems[0]


@pytest.mark.parametrize(
    ("name", "data", "model", "refusal"),
    [
        ("a.u2p", IMAGE, Model.U2P, None),
        ("a.u2l", IMAGE, Model.U2PL, None),
        ("a.u64", IMAGE, Model.U64, None),
        ("a.u64", IMAGE, Model.U64E, None),
        ("a.ue2", IMAGE, Model.U64E2, None),
        ("a.u2p", IMAGE, Model.U2PL, "a .u2p image; Ultimate II\\+L takes .u2l"),
        ("a.u2p", IMAGE, Model.U64, "Ultimate 64 takes .u64"),
        ("a.u64", IMAGE, Model.U64E2, "takes .ue2"),
        ("a.u64", IMAGE, Model.U2P, "takes .u2p"),
        ("a.bin", IMAGE, Model.U2P, "a .bin image"),
        ("a", IMAGE, Model.U2P, "takes .u2p"),
        ("a.u2p", IMAGE, Model.UNKNOWN, "the device model is unknown"),
        ("a.u2p", IMAGE, Model.U2, "takes .u2u or .u2r images"),
        ("a.u2r", IMAGE, Model.U2, "cannot be validated"),
        ("a.cfw", _multi("Ultimate_NiosII"), Model.U2P, None),
        (
            "a.cfw",
            _multi("Ultimate_NiosII"),
            Model.U2PL,
            "built for product family 'Ultimate_NiosII'",
        ),
        ("a.cfw", _multi("Ultimate RiscV"), Model.U2PL, None),
        ("a.cfw", _multi("Ultimate RiscV"), Model.U2, "product family"),
        ("a.cfw", _multi("U64MK1"), Model.U64E, None),
        ("a.cfw", _multi("U64MK1"), Model.U64E2, "a Ultimate 64-II is 'U64MK2'"),
        ("a.cfw", _multi("U64MK2"), Model.UNKNOWN, "model is unknown"),
        ("a.cfw", _multi(product="Ultimate II+"), Model.U2P, None),
        ("a.cfw", _multi(product="Ultimate II+"), Model.U2PL, "built for 'Ultimate II\\+', not"),
        (
            "a.cfw",
            _multi("Ultimate_NiosII", "Ultimate II+L"),
            Model.U2P,
            "built for 'Ultimate II\\+L'",
        ),
        ("a.cfw", _multi(product="Ultimate 64 Elit"), Model.U64E, None),
        ("a.cfw", _multi(), Model.U2P, "names neither family nor product"),
    ],
)
def test_check_compatibility(tmp_path, name, data, model, refusal):
    info = inspect_image(_image(tmp_path, name, data))
    if refusal is None:
        check_compatibility(info, model)
    else:
        with pytest.raises(IncompatibleFirmwareError, match=refusal):
            check_compatibility(info, model)


def test_parse_listing_keeps_official_archives_in_version_order():
    releases = parse_listing(LISTING)
    assert [r.archive for r in releases] == [
        "1541u2_3.7.zip",
        "u2plus_3.9.zip",
        "u2pl_3.11a.zip",
        "ultimate_3.16.zip",
    ]
    assert [r.version for r in releases] == ["3.7", "3.9", "3.11a", "3.16"]
    assert [r.models for r in releases[:3]] == [("u2",), ("u2p",), ("u2pl",)]
    assert releases[3].models == ("u2", "u2p", "u2pl", "u64", "u64e", "u64e2")
    assert releases[3] == Release(
        "ultimate_3.16.zip",
        "3.16",
        len(ARCHIVE),
        _blob_sha1(ARCHIVE),
        "https://releases.test/dl/ultimate_3.16.zip",
        releases[3].models,
    )
    assert releases[2].covers(Model.U2PL) and not releases[2].covers(Model.U2P)


def test_parse_listing_tolerates_sparse_entries_and_rejects_non_lists():
    (release,) = parse_listing([{"type": "file", "name": "u2plus_3.10j.zip"}])
    assert (release.size, release.blob_sha1, release.url) == (0, "", "")
    assert parse_listing([]) == []
    with pytest.raises(FirmwareError, match="not a list"):
        parse_listing({"message": "API rate limit exceeded"})


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (Model.U2P, "update/ultimate.u2p"),
        (Model.U64, "ultimate.u64"),
        (Model.U64E, "ultimate.u64"),
    ],
)
def test_safe_member_selects_the_image_for_the_model(tmp_path, model, expected):
    with zipfile.ZipFile(_image(tmp_path, "ultimate_3.16.zip", ARCHIVE)) as bundle:
        assert safe_member(bundle, model).filename == expected


@pytest.mark.parametrize(
    ("members", "model", "error", "message"),
    [
        ({"../evil.u2p": IMAGE}, Model.U2P, FirmwareError, "unsafe path"),
        ({"a/../../evil.u2p": IMAGE}, Model.U2P, FirmwareError, "unsafe path"),
        ({"/abs/evil.u2p": IMAGE}, Model.U2P, FirmwareError, "unsafe path"),
        ({"C:\\evil.u2p": IMAGE}, Model.U2P, FirmwareError, "unsafe path"),
        ({"..\\evil.u2p": IMAGE}, Model.U2P, FirmwareError, "unsafe path"),
        ({"good.u2p": IMAGE, "../evil.u2p": IMAGE}, Model.U2P, FirmwareError, "unsafe path"),
        ({"bomb.u2p": bytes(2_000_000)}, Model.U2P, FirmwareError, "implausibly large"),
        (
            {"a.u2p": IMAGE, "b/c.U2P": IMAGE},
            Model.U2P,
            IncompatibleFirmwareError,
            "several .u2p images: a.u2p, b/c.U2P",
        ),
        (
            {"a.u64": IMAGE, "notes.txt": b"x"},
            Model.U2P,
            IncompatibleFirmwareError,
            "no .u2p image for Ultimate II\\+",
        ),
        ({"dir.u2p/": b""}, Model.U2P, IncompatibleFirmwareError, "no .u2p image"),
        ({}, Model.U64E2, IncompatibleFirmwareError, "no .ue2 image"),
        (
            {"a.u2u": IMAGE, "a.u2r": IMAGE},
            Model.U2,
            IncompatibleFirmwareError,
            "no image can be selected automatically for Ultimate II$",
        ),
        ({"a.u2p": IMAGE}, Model.UNKNOWN, IncompatibleFirmwareError, "no image can be selected"),
    ],
)
def test_safe_member_rejects(tmp_path, members, model, error, message):
    with zipfile.ZipFile(_image(tmp_path, "archive.zip", _zip(members))) as bundle:
        with pytest.raises(error, match=message) as caught:
            safe_member(bundle, model)
        assert caught.type is error


def test_safe_member_ignores_unsafe_entries_of_other_kinds(tmp_path):
    members = {"../evil.txt": b"x", "/abs.u64": IMAGE, "ok.u2p": IMAGE}
    with zipfile.ZipFile(_image(tmp_path, "archive.zip", _zip(members))) as bundle:
        assert safe_member(bundle, Model.U2P).filename == "ok.u2p"


def test_safe_member_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(firmware, "MAX_IMAGE_SIZE", len(IMAGE) - 1)
    archive = _zip({"a.u2p": IMAGE}, zipfile.ZIP_STORED)
    with (
        zipfile.ZipFile(_image(tmp_path, "archive.zip", archive)) as bundle,
        pytest.raises(FirmwareError, match="implausibly large"),
    ):
        safe_member(bundle, Model.U2P)


def test_releases_are_fetched_then_served_from_the_cache(store, upstream):
    online = store.releases()
    assert [r.version for r in online] == ["3.7", "3.9", "3.11a", "3.16"]
    request = upstream.requests[0]
    assert str(request.url) == LISTING_URL
    assert request.headers["accept"] == "application/vnd.github+json"
    assert request.headers["user-agent"] == "u2pctl"
    index = json.loads((store.directory / "releases.json").read_text())
    assert index["source"] == LISTING_URL and len(index["releases"]) == 4
    upstream.failure = httpx.ConnectError("offline")
    assert store.releases(offline=True) == online
    assert len(upstream.requests) == 1
    with pytest.raises(FirmwareError, match=r"cannot fetch the release list.*\(try --offline\)"):
        store.releases()


@pytest.mark.parametrize("listing", [b"<html>rate limited</html>", {"message": "rate limit"}, None])
def test_unusable_release_list(tmp_path, listing):
    upstream = Upstream(listing=listing)
    if listing is None:
        upstream = Upstream()
        upstream.listing = []
        store = FirmwareStore(
            tmp_path, url="https://releases.test/gone", transport=httpx.MockTransport(upstream)
        )
    else:
        store = upstream.store(tmp_path)
    with pytest.raises(FirmwareError):
        store.releases()
    assert not (tmp_path / "releases.json").exists()


def test_offline_without_a_cached_list(store, upstream):
    with pytest.raises(FirmwareError, match="no cached release list"):
        store.releases(offline=True)
    assert upstream.requests == []


def test_store_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv(firmware.CACHE_ENV, str(tmp_path / "c"))
    monkeypatch.setenv(firmware.RELEASES_URL_ENV, "https://mirror.test/list")
    store = FirmwareStore()
    assert (store.directory, store.url) == (tmp_path / "c", "https://mirror.test/list")
    monkeypatch.delenv(firmware.CACHE_ENV)
    monkeypatch.delenv(firmware.RELEASES_URL_ENV)
    assert FirmwareStore().url == firmware.RELEASES_URL
    assert firmware.cache_dir().name == "u2pctl"


@pytest.mark.parametrize(
    ("wanted", "archive"), [("3.16", "ultimate_3.16.zip"), ("v3.11A", "u2pl_3.11a.zip")]
)
def test_find_release(store, wanted, archive):
    assert store.find(wanted).archive == archive
    assert store.find(wanted, offline=True).archive == archive


@pytest.mark.parametrize("wanted", ["3.15", "3.11", "latest", ""])
def test_find_unknown_release(store, wanted):
    with pytest.raises(FirmwareError, match="no official release"):
        store.find(wanted)


def test_download_verifies_and_records_the_archive(store, upstream):
    release = store.find("3.16")
    seen: list[int] = []
    path = store.download(release, progress=seen.append)
    assert path == store.directory / "archives" / "ultimate_3.16.zip"
    assert path.read_bytes() == ARCHIVE and sum(seen) == len(ARCHIVE)
    assert [p.name for p in path.parent.iterdir()] == ["ultimate_3.16.zip"]
    manifest = json.loads((store.directory / "manifest.json").read_text())
    record = manifest["ultimate_3.16.zip"]
    assert record["sha256"] == hashlib.sha256(ARCHIVE).hexdigest()
    assert (record["size"], record["git_blob_sha1"], record["version"]) == (
        len(ARCHIVE),
        _blob_sha1(ARCHIVE),
        "3.16",
    )
    assert record["source"] == release.url


def test_cached_archive_is_reused_and_reverified(store, upstream):
    release = store.find("3.16")
    path = store.download(release)
    fetched = len(upstream.requests)
    upstream.failure = httpx.ConnectError("offline")
    assert store.download(release) == path
    assert store.download(release, offline=True) == path
    assert len(upstream.requests) == fetched
    path.write_bytes(CORRUPT)
    for offline in (True, False):
        with pytest.raises(VerificationError, match="no longer matches the checksum"):
            store.download(release, offline=offline)
    assert len(upstream.requests) == fetched


def test_archive_without_a_manifest_record_is_fetched_again(store, upstream):
    release = store.find("3.16")
    target = store.archive_path(release)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"planted")
    with pytest.raises(FirmwareError, match="not in the cache and --offline"):
        store.download(release, offline=True)
    assert store.download(release).read_bytes() == ARCHIVE


@pytest.mark.parametrize(
    ("served", "changes", "error", "message"),
    [
        (CORRUPT, {}, VerificationError, "does not match the upstream listing"),
        (ARCHIVE + b"\x00", {}, VerificationError, "does not match the upstream listing"),
        (ARCHIVE[:-1], {}, VerificationError, "does not match the upstream listing"),
        (ARCHIVE, {"blob_sha1": ""}, VerificationError, "does not match the upstream listing"),
        (None, {}, FirmwareError, "cannot download ultimate_3.16.zip"),
        (ARCHIVE, {"url": ""}, FirmwareError, "no usable download location"),
        (
            ARCHIVE,
            {"size": firmware.MAX_ARCHIVE_SIZE + 1},
            FirmwareError,
            "no usable download location",
        ),
    ],
)
def test_bad_downloads_leave_nothing_behind(tmp_path, served, changes, error, message):
    upstream = Upstream(files={} if served is None else {"ultimate_3.16.zip": served})
    store = upstream.store(tmp_path / "cache")
    release = Release(**{**vars(store.find("3.16")), **changes})
    with pytest.raises(error, match=message) as caught:
        store.download(release)
    assert caught.type is error
    archives = store.directory / "archives"
    assert not archives.exists() or not list(archives.iterdir())
    assert not (store.directory / "manifest.json").exists()


def test_download_stops_at_the_size_limit(store, monkeypatch):
    release = store.find("3.16")
    monkeypatch.setattr(firmware, "MAX_ARCHIVE_SIZE", len(ARCHIVE) - 1)
    with pytest.raises(FirmwareError, match="download exceeds the size limit"):
        store.download(Release(**{**vars(release), "size": 10}))
    assert not list((store.directory / "archives").iterdir())


def test_offline_download_needs_the_cache(store, upstream):
    release = store.find("3.16")
    fetched = len(upstream.requests)
    with pytest.raises(FirmwareError, match="not in the cache and --offline was given"):
        store.download(release, offline=True)
    assert len(upstream.requests) == fetched


def test_extract_image(store):
    archive = store.download(store.find("3.16"))
    image = store.extract_image(archive, Model.U2P)
    assert image == store.directory / "images" / "ultimate_3.16" / "ultimate.u2p"
    assert image.read_bytes() == IMAGE
    check_compatibility(inspect_image(image), Model.U2P)
    assert store.extract_image(archive, Model.U64E).name == "ultimate.u64"
    with pytest.raises(IncompatibleFirmwareError, match=r"no \.ue2 image"):
        store.extract_image(archive, Model.U64E2)


def test_extract_image_rejects_non_archives_and_lying_headers(store, tmp_path, monkeypatch):
    with pytest.raises(FirmwareError, match="not a zip archive"):
        store.extract_image(_image(tmp_path, "fake.zip", b"PK\x03\x04 but not really"), Model.U2P)
    archive = _image(tmp_path, "evil.zip", _zip({"../../evil.u2p": IMAGE}))
    with pytest.raises(FirmwareError, match="unsafe path"):
        store.extract_image(archive, Model.U2P)
    assert not (store.directory / "images").exists()
    monkeypatch.setattr(firmware, "safe_member", lambda bundle, model: bundle.infolist()[0])
    monkeypatch.setattr(firmware, "MAX_IMAGE_SIZE", 16)
    with pytest.raises(FirmwareError, match="expands beyond the size limit"):
        store.extract_image(_image(tmp_path, "big.zip", _zip({"a.u2p": IMAGE})), Model.U2P)


@pytest.mark.parametrize(
    ("installed", "model", "status", "latest"),
    [
        ("3.14d", Model.U2P, Status.UPDATE_AVAILABLE, "3.16"),
        ("3.16", Model.U2P, Status.UP_TO_DATE, "3.16"),
        ("v3.16-6-ga7c16e895", Model.U64, Status.UP_TO_DATE, "3.16"),
        ("3.17", Model.U2PL, Status.UP_TO_DATE, "3.16"),
        ("3.16beta2", Model.U2, Status.UPDATE_AVAILABLE, "3.16"),
        ("nightly", Model.U2P, Status.UNKNOWN, "3.16"),
        ("3.14d", Model.UNKNOWN, Status.UNKNOWN, None),
    ],
)
def test_check_device(installed, model, status, latest):
    result = check_device(installed, model, parse_listing(LISTING))
    assert result == {
        "installed": installed,
        "model": model.value,
        "latest": latest,
        "archive": "ultimate_3.16.zip" if latest else None,
        "status": status,
    }


def test_check_device_uses_the_newest_archive_for_the_model():
    releases = parse_listing(LISTING[1:4])
    assert check_device("3.7", Model.U2P, releases)["archive"] == "u2plus_3.9.zip"
    assert check_device("3.11a", Model.U2PL, releases)["status"] is Status.UP_TO_DATE
    assert check_device("3.14", Model.U64, releases)["status"] is Status.UNKNOWN
    assert firmware.newest_for(releases, Model.U2).version == "3.7"
    assert firmware.newest_for([], Model.U2) is None


def test_upgrade_state_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv(firmware.STATE_ENV, str(tmp_path))
    fresh = UpgradeState.load("den/../1", host="den.lan")
    assert (fresh.status, fresh.host, fresh.updated_utc) == (Status.UNKNOWN, "den.lan", "")
    fresh.status = Status.AWAITING_MANUAL_UPDATE
    fresh.target_version, fresh.remote_path, fresh.image_sha256 = (
        "3.16",
        "/Usb0/fw/u.u2p",
        "ab" * 32,
    )
    fresh.save()
    assert [p.name for p in (tmp_path / "upgrades").iterdir()] == ["den_.._1.json"]
    loaded = UpgradeState.load("den/../1")
    assert loaded == fresh and loaded.status is Status.AWAITING_MANUAL_UPDATE
    assert loaded.updated_utc.endswith("Z")
    assert UpgradeState.load("other").device == "other"
    monkeypatch.delenv(firmware.STATE_ENV)
    assert firmware.state_dir().name == "u2pctl"


@pytest.mark.parametrize(
    ("installed", "expected", "matches"),
    [
        ("3.16", "3.16", True),
        ("v3.16-6-ga7c16e895", "3.16", True),
        ("3.16", "v3.16-2-gabc", True),
        ("3.14d", "3.14", False),
        ("3.14d", "3.16", False),
        ("nightly", "nightly", True),
        ("nightly", "3.16", False),
        ("3.16", "stable", False),
    ],
)
def test_verify_installed(installed, expected, matches):
    assert firmware.verify_installed(FakeClient(installed), expected) == (matches, installed)


def test_wait_for_version_polls_until_the_device_reports_it():
    client = FakeClient(
        DeviceUnreachableError("rebooting"), "3.14d", DeviceUnreachableError("x"), "3.16"
    )
    sleeps: list[float] = []
    now = iter(range(100))
    result = firmware.wait_for_version(
        client, "3.16", timeout=50, interval=2.5, sleep=sleeps.append, clock=lambda: next(now)
    )
    assert result == (True, "3.16")
    assert (client.polls, sleeps) == (4, [2.5, 2.5, 2.5])


def test_wait_for_version_gives_up_at_the_deadline():
    sleeps: list[float] = []
    now = iter([0.0, 4.0, 8.0, 12.0])
    result = firmware.wait_for_version(
        FakeClient("3.14d"), "3.16", timeout=10, sleep=sleeps.append, clock=lambda: next(now)
    )
    assert result == (False, "3.14d")
    assert sleeps == [5.0, 5.0]
    unreachable = FakeClient(DeviceUnreachableError("gone"))
    assert firmware.wait_for_version(
        unreachable, "3.16", timeout=0, sleep=sleeps.append, clock=lambda: 1.0
    ) == (False, "")
    assert unreachable.polls == 1


class FakeFtp:
    def __init__(self):
        self.calls: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append(("close",))

    def mkdir(self, path, *, parents=False):
        self.calls.append(("mkdir", path, parents))

    def upload(self, local, remote, *, overwrite, verify, progress):
        self.calls.append(("upload", local.name, remote, overwrite, verify))
        progress(local.stat().st_size)
        return hashlib.sha256(local.read_bytes()).hexdigest()


class StagingClient(FakeClient):
    def __init__(self, product):
        super().__init__("3.14d")
        self.product = product
        self.session = FakeFtp()

    def info(self):
        return DeviceInfo(product=self.product, firmware_version="3.14d")

    def ftp(self):
        return self.session


def test_stage_image_uploads_a_compatible_image(tmp_path):
    client = StagingClient("Ultimate II+")
    seen: list[int] = []
    remote, digest = firmware.stage_image(
        client, _image(tmp_path, "ultimate.u2p"), stage_dir="/Usb0/firmware", progress=seen.append
    )
    assert (remote, digest) == ("/Usb0/firmware/ultimate.u2p", hashlib.sha256(IMAGE).hexdigest())
    assert client.session.calls == [
        ("mkdir", "/Usb0/firmware", True),
        ("upload", "ultimate.u2p", "/Usb0/firmware/ultimate.u2p", False, True),
        ("close",),
    ]
    assert seen == [len(IMAGE)]


@pytest.mark.parametrize(
    ("product", "name", "data"),
    [
        ("Ultimate 64", "ultimate.u2p", IMAGE),
        ("Ultimate II+", "ultimate.u2p", IMAGE[:-1]),
        ("Ultimate II", "ultimate.u2p", IMAGE),
        ("Mystery Box", "ultimate.u2p", IMAGE),
    ],
)
def test_stage_image_refuses_before_connecting(tmp_path, product, name, data):
    client = StagingClient(product)
    with pytest.raises(IncompatibleFirmwareError):
        firmware.stage_image(client, _image(tmp_path, name, data), stage_dir="/Usb0/firmware")
    assert not client.session.calls


def test_manual_steps_end_with_verification():
    assert "firmware verify" in firmware.MANUAL_STEPS[-1]
    assert any("Flash Runtime?" in step for step in firmware.MANUAL_STEPS)
