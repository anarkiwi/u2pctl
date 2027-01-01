"""Firmware releases, update images, staging and upgrade tracking.

The Ultimate has no network call that installs firmware. An update file is run from the
device's own menu, and on the cartridges the updater then asks "Flash Runtime?" on the
C64 screen and waits for the machine to be switched off. Everything here stops at
placing a verified image on the device and, later, checking what the device reports.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import posixpath
import re
import struct
import time
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
import platformdirs

from .backup import atomic_write
from .client import UltimateClient
from .exceptions import (
    FirmwareError,
    IncompatibleFirmwareError,
    UltimateError,
    VerificationError,
)
from .models import Model
from .transports.ftp import FtpTransport, sha256_file
from .versions import FirmwareVersion

RELEASES_URL = "https://api.github.com/repos/GideonZ/ultimate_releases/contents/"
RELEASES_URL_ENV = "U2PCTL_RELEASES_URL"
CACHE_ENV = "U2PCTL_CACHE_DIR"
STATE_ENV = "U2PCTL_STATE_DIR"
APP_NAME = "u2pctl"

MULTI_TARGET_MAGIC = bytes.fromhex("dead1541")
PRE_HEADER_SIZE = 36
CHUNK_HEADER = struct.Struct("<III")
MAX_IMAGE_SIZE = 64 * 1024 * 1024
MAX_ARCHIVE_SIZE = 256 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200

IMAGE_EXTENSION = {
    Model.U2P: "u2p",
    Model.U2PL: "u2l",
    Model.U64: "u64",
    Model.U64E: "u64",
    Model.U64E2: "ue2",
}
PRODUCT_FAMILY = {
    Model.U2: "Ultimate_RiscV",
    Model.U2P: "Ultimate_NiosII",
    Model.U2PL: "Ultimate RiscV",
    Model.U64: "U64MK1",
    Model.U64E: "U64MK1",
    Model.U64E2: "U64MK2",
}
RAW_EXTENSIONS = ("u2u", "u2r")
MULTI_TARGET_EXTENSION = "cfw"

_ARCHIVE = re.compile(r"^(?P<family>ultimate|u2plus|u2pl|1541u2)_(?P<version>[0-9][\w.]*)\.zip$")
_ARCHIVE_MODELS = {
    "ultimate": frozenset(Model) - {Model.UNKNOWN},
    "u2plus": frozenset({Model.U2P}),
    "u2pl": frozenset({Model.U2PL}),
    "1541u2": frozenset({Model.U2}),
}

MANUAL_STEPS = (
    "On the C64, open the Ultimate menu and browse to the staged file.",
    "Press RETURN on it and choose 'Run Update'.",
    "Answer YES to 'Flash Runtime?' and wait until the updater has finished.",
    "When it says so, switch the machine off and on again.",
    "Then run 'u2pctl firmware verify' to confirm the installed version.",
)


INTERNAL_STORAGE = frozenset({"flash", "temp"})


class Status(StrEnum):
    UP_TO_DATE = "UP_TO_DATE"
    UPDATE_AVAILABLE = "UPDATE_AVAILABLE"
    DOWNLOADED = "DOWNLOADED"
    STAGED = "STAGED"
    AWAITING_MANUAL_UPDATE = "AWAITING_MANUAL_UPDATE"
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    INCOMPATIBLE = "INCOMPATIBLE"
    UNKNOWN = "UNKNOWN"


def cache_dir() -> Path:
    return Path(os.environ.get(CACHE_ENV) or platformdirs.user_cache_dir(APP_NAME))


def state_dir() -> Path:
    return Path(os.environ.get(STATE_ENV) or platformdirs.user_state_dir(APP_NAME))


def git_blob_sha1(path: Path) -> str:
    """The object id git gives a file: what the release listing reports for each archive."""
    digest = hashlib.sha1(b"blob %d\0" % path.stat().st_size, usedforsecurity=False)
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class Chunk:
    load_address: int
    length: int
    start_address: int


@dataclass
class ImageInfo:
    """What can be read out of an update file without running it."""

    path: str
    size: int
    sha256: str
    extension: str
    container: str
    family: str = ""
    product_name: str = ""
    chunks: list[Chunk] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.problems


def inspect_image(path: Path) -> ImageInfo:
    """Parse the container of an update file and report anything malformed.

    ``.u2p``, ``.u2l``, ``.u64`` and ``.ue2`` files are a sequence of chunks, each a
    little-endian header of load address, length and start address followed by the data.
    A ``.cfw`` file puts a pre-header naming the product family in front of that.
    ``.u2u`` and ``.u2r`` files are bare code with nothing to check.
    """
    size = path.stat().st_size
    extension = path.suffix.lstrip(".").lower()
    info = ImageInfo(str(path), size, sha256_file(path), extension, "chunked")
    if size > MAX_IMAGE_SIZE:
        info.problems.append(f"{size} bytes is larger than any update image")
        return info
    data = path.read_bytes()
    if extension in RAW_EXTENSIONS:
        info.container = "raw"
        info.problems.append(f".{extension} images have no header that can be validated")
        return info
    if data[:4] == MULTI_TARGET_MAGIC:
        info.container = "multi-target"
        if size < PRE_HEADER_SIZE:
            info.problems.append("truncated multi-target header")
            return info
        info.family = data[4:20].split(b"\0")[0].decode("latin-1")
        info.product_name = data[20:36].split(b"\0")[0].decode("latin-1")
        data = data[PRE_HEADER_SIZE:]
        if extension != MULTI_TARGET_EXTENSION:
            info.problems.append(f"multi-target image with extension .{extension}")
    elif extension == MULTI_TARGET_EXTENSION:
        info.problems.append(".cfw file without the multi-target header")
    offset = 0
    while offset < len(data):
        if len(data) - offset < CHUNK_HEADER.size:
            info.problems.append(f"{len(data) - offset} stray bytes after the last chunk")
            break
        chunk = Chunk(*CHUNK_HEADER.unpack_from(data, offset))
        offset += CHUNK_HEADER.size
        if chunk.length == 0 or chunk.length > len(data) - offset:
            info.problems.append(
                f"chunk at offset {offset - CHUNK_HEADER.size} claims {chunk.length} bytes, "
                f"{len(data) - offset} remain"
            )
            break
        info.chunks.append(chunk)
        offset += chunk.length
    if not info.chunks and not info.problems:
        info.problems.append("no chunks")
    if info.chunks and not any(c.start_address for c in info.chunks):
        info.problems.append("no chunk gives a start address")
    return info


def check_compatibility(image: ImageInfo, model: Model) -> None:
    """Raise IncompatibleFirmwareError unless the image is demonstrably for ``model``."""
    if not image.valid:
        raise IncompatibleFirmwareError(
            f"{image.path}: cannot be validated: {'; '.join(image.problems)}"
        )
    if model not in PRODUCT_FAMILY:
        raise IncompatibleFirmwareError(f"{image.path}: the device model is unknown")
    if image.container == "multi-target":
        if image.family and image.family != PRODUCT_FAMILY[model]:
            raise IncompatibleFirmwareError(
                f"{image.path}: built for product family {image.family!r}, "
                f"a {model.product_name} is {PRODUCT_FAMILY[model]!r}"
            )
        if image.product_name and image.product_name != model.product_name[:16]:
            raise IncompatibleFirmwareError(
                f"{image.path}: built for {image.product_name!r}, not {model.product_name}"
            )
        if not image.family and not image.product_name:
            raise IncompatibleFirmwareError(f"{image.path}: names neither family nor product")
        return
    wanted = IMAGE_EXTENSION.get(model)
    if wanted is None:
        raise IncompatibleFirmwareError(
            f"{model.product_name} takes .u2u or .u2r images depending on its CPU core, which "
            "cannot be read over the network; choose the file at the device"
        )
    if image.extension != wanted:
        raise IncompatibleFirmwareError(
            f"{image.path}: a .{image.extension} image; {model.product_name} takes .{wanted}"
        )


@dataclass(frozen=True)
class Release:
    """One official archive in the upstream release repository."""

    archive: str
    version: str
    size: int
    blob_sha1: str
    url: str
    models: tuple[str, ...]

    @property
    def parsed(self) -> FirmwareVersion | None:
        return FirmwareVersion.try_parse(self.version)

    def covers(self, model: Model) -> bool:
        return model.value in self.models


def parse_listing(entries: Any) -> list[Release]:
    """Turn a GitHub directory listing into releases, ignoring everything unofficial."""
    if not isinstance(entries, list):
        raise FirmwareError("release listing is not a list")
    releases = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "file":
            continue
        match = _ARCHIVE.match(str(entry.get("name", "")))
        if not match or FirmwareVersion.try_parse(match["version"]) is None:
            continue
        releases.append(
            Release(
                archive=str(entry["name"]),
                version=match["version"],
                size=int(entry.get("size", 0)),
                blob_sha1=str(entry.get("sha", "")),
                url=str(entry.get("download_url", "")),
                models=tuple(sorted(m.value for m in _ARCHIVE_MODELS[match["family"]])),
            )
        )
    return sorted(releases, key=lambda r: (r.parsed, r.archive))


def safe_member(archive: zipfile.ZipFile, model: Model) -> zipfile.ZipInfo:
    """Pick the one update image for ``model`` in a release archive, refusing unsafe entries."""
    wanted = IMAGE_EXTENSION.get(model)
    if wanted is None:
        raise IncompatibleFirmwareError(
            f"no image can be selected automatically for {model.product_name}"
        )
    candidates = []
    for member in archive.infolist():
        name = PurePosixPath(member.filename.replace("\\", "/"))
        if member.is_dir() or name.suffix.lower() != f".{wanted}":
            continue
        if name.is_absolute() or ".." in name.parts or ":" in member.filename:
            raise FirmwareError(f"archive entry {member.filename!r} has an unsafe path")
        if member.file_size > MAX_IMAGE_SIZE or (
            member.compress_size and member.file_size / member.compress_size > MAX_COMPRESSION_RATIO
        ):
            raise FirmwareError(f"archive entry {member.filename!r} is implausibly large")
        candidates.append(member)
    if not candidates:
        raise IncompatibleFirmwareError(
            f"{archive.filename}: no .{wanted} image for {model.product_name}"
        )
    if len(candidates) > 1:
        names = ", ".join(m.filename for m in candidates)
        raise IncompatibleFirmwareError(f"{archive.filename}: several .{wanted} images: {names}")
    return candidates[0]


class FirmwareStore:
    """The local cache of the release listing, downloaded archives and extracted images."""

    def __init__(
        self,
        directory: Path | None = None,
        *,
        url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.directory = directory or cache_dir()
        self.url = url or os.environ.get(RELEASES_URL_ENV) or RELEASES_URL
        self._transport = transport
        self._timeout = timeout

    @property
    def _index(self) -> Path:
        return self.directory / "releases.json"

    @property
    def _manifest(self) -> Path:
        return self.directory / "manifest.json"

    def _http(self) -> httpx.Client:
        return httpx.Client(
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=True,
            headers={"Accept": "application/vnd.github+json", "User-Agent": APP_NAME},
        )

    def releases(self, *, offline: bool = False) -> list[Release]:
        """The official releases: fetched and cached, or read from the cache when offline."""
        if not offline:
            try:
                with self._http() as http:
                    response = http.get(self.url)
                    response.raise_for_status()
                    listing = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise FirmwareError(
                    f"cannot fetch the release list from {self.url}: {exc} (try --offline)"
                ) from exc
            releases = parse_listing(listing)
            document = {
                "fetched_utc": _now(),
                "source": self.url,
                "releases": [asdict(r) for r in releases],
            }
            atomic_write(self._index, json.dumps(document, indent=2))
            return releases
        if not self._index.exists():
            raise FirmwareError(
                "no cached release list; run 'u2pctl firmware releases' online once"
            )
        try:
            document = json.loads(self._index.read_text(encoding="utf-8"))
            return [Release(**{**r, "models": tuple(r["models"])}) for r in document["releases"]]
        except (ValueError, KeyError, TypeError) as exc:
            raise FirmwareError(f"{self._index} is damaged ({exc}); delete it") from exc

    def find(self, version: str, *, offline: bool = False) -> Release:
        wanted = FirmwareVersion.try_parse(version)
        matches = [r for r in self.releases(offline=offline) if wanted and r.parsed == wanted]
        if not matches:
            raise FirmwareError(f"no official release {version!r}; see 'u2pctl firmware releases'")
        return matches[-1]

    def _read_manifest(self) -> dict[str, Any]:
        if self._manifest.exists():
            return dict(json.loads(self._manifest.read_text(encoding="utf-8")))
        return {}

    def archive_path(self, release: Release) -> Path:
        return self.directory / "archives" / release.archive

    def download(
        self,
        release: Release,
        *,
        offline: bool = False,
        progress: Callable[[int], None] | None = None,
    ) -> Path:
        """Fetch a release archive, or reuse the cached copy after re-checking its SHA-256.

        A fresh download is compared with the size and git object id in the release
        listing. That detects a damaged transfer; it is not a signature.
        """
        target = self.archive_path(release)
        manifest = self._read_manifest()
        known = manifest.get(release.archive)
        if target.exists() and known:
            if sha256_file(target) != known["sha256"]:
                raise VerificationError(f"{target} no longer matches the checksum recorded for it")
            return target
        if offline:
            raise FirmwareError(f"{release.archive} is not in the cache and --offline was given")
        if not release.url or release.size > MAX_ARCHIVE_SIZE:
            raise FirmwareError(f"{release.archive}: no usable download location")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".part")
        try:
            with self._http() as http, http.stream("GET", release.url) as response:
                response.raise_for_status()
                with partial.open("wb") as handle:
                    for block in response.iter_bytes(1 << 16):
                        handle.write(block)
                        if progress:
                            progress(len(block))
                        if handle.tell() > MAX_ARCHIVE_SIZE:
                            raise FirmwareError(
                                f"{release.archive}: download exceeds the size limit"
                            )
            if (
                partial.stat().st_size != release.size
                or git_blob_sha1(partial) != release.blob_sha1
            ):
                raise VerificationError(
                    f"{release.archive}: download does not match the upstream listing"
                )
            partial.replace(target)
        except httpx.HTTPError as exc:
            raise FirmwareError(f"cannot download {release.archive}: {exc}") from exc
        finally:
            partial.unlink(missing_ok=True)
        manifest[release.archive] = {
            "sha256": sha256_file(target),
            "size": release.size,
            "git_blob_sha1": release.blob_sha1,
            "version": release.version,
            "downloaded_utc": _now(),
            "source": release.url,
        }
        atomic_write(self._manifest, json.dumps(manifest, indent=2))
        return target

    def extract_image(self, archive: Path, model: Model) -> Path:
        """Extract only the image for ``model`` into the cache, under a flat, safe name."""
        try:
            with zipfile.ZipFile(archive) as bundle:
                member = safe_member(bundle, model)
                target = (
                    self.directory / "images" / archive.stem / PurePosixPath(member.filename).name
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(member) as source:
                    data = source.read(MAX_IMAGE_SIZE + 1)
        except zipfile.BadZipFile as exc:
            raise FirmwareError(f"{archive}: not a zip archive") from exc
        if len(data) > MAX_IMAGE_SIZE:
            raise FirmwareError(f"{archive}: image expands beyond the size limit")
        atomic_write(target, data)
        return target


def newest_for(releases: list[Release], model: Model) -> Release | None:
    candidates = [r for r in releases if r.covers(model)]
    return candidates[-1] if candidates else None


def check_device(installed: str, model: Model, releases: list[Release]) -> dict[str, Any]:
    """Compare an installed version with the newest official release for the model."""
    current = FirmwareVersion.try_parse(installed)
    latest = newest_for(releases, model)
    result: dict[str, Any] = {
        "installed": installed,
        "model": model.value,
        "latest": latest.version if latest else None,
        "archive": latest.archive if latest else None,
    }
    if current is None or latest is None or latest.parsed is None:
        result["status"] = Status.UNKNOWN
    elif latest.parsed > current.release:
        result["status"] = Status.UPDATE_AVAILABLE
    else:
        result["status"] = Status.UP_TO_DATE
    return result


@dataclass
class UpgradeState:
    """Where a device is in an upgrade. Saved so a later command can pick it up."""

    device: str
    host: str
    status: Status = Status.UNKNOWN
    installed_before: str = ""
    target_version: str = ""
    image: str = ""
    image_sha256: str = ""
    remote_path: str = ""
    backup: str = ""
    detail: str = ""
    updated_utc: str = ""

    @staticmethod
    def path_for(device: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", device)
        return state_dir() / "upgrades" / f"{safe}.json"

    @classmethod
    def load(cls, device: str, host: str = "") -> UpgradeState:
        path = cls.path_for(device)
        if not path.exists():
            return cls(device=device, host=host)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{**data, "status": Status(data["status"])})
        except (ValueError, KeyError, TypeError) as exc:
            raise FirmwareError(f"{path} is damaged ({exc}); delete it") from exc

    def save(self) -> None:
        self.updated_utc = _now()
        atomic_write(
            self.path_for(self.device),
            json.dumps({**asdict(self), "status": self.status.value}, indent=2),
        )


def resolve_stage_dir(ftp: FtpTransport, stage_dir: str | None = None) -> str:
    """``stage_dir``, or ``/<storage>/firmware`` on the device's only removable storage."""
    if stage_dir:
        return stage_dir
    storage = [
        entry.name
        for entry in ftp.listdir("/")
        if entry.is_dir and entry.name.lower() not in INTERNAL_STORAGE
    ]
    if len(storage) != 1:
        raise FirmwareError(
            f"cannot choose where to stage: the device has {len(storage)} removable storage "
            f"devices ({', '.join(storage) or 'none'}); name a directory with --stage-dir"
        )
    return f"/{storage[0]}/firmware"


def stage_image(
    client: UltimateClient,
    image: Path,
    *,
    stage_dir: str | None = None,
    overwrite: bool = False,
    progress: Callable[[int], None] | None = None,
) -> tuple[str, str]:
    """Validate an image for the device, upload it and read it back.

    Returns the remote path and the SHA-256 both copies share. The image is only on the
    device's storage afterwards; nothing has been installed.
    """
    info = client.info()
    check_compatibility(inspect_image(image), info.model)
    with client.ftp() as ftp:
        stage_dir = resolve_stage_dir(ftp, stage_dir)
        remote = posixpath.join(stage_dir, image.name)
        ftp.mkdir(stage_dir, parents=True)
        try:
            digest = ftp.upload(image, remote, overwrite=overwrite, verify=True, progress=progress)
        except VerificationError:
            with contextlib.suppress(UltimateError):
                ftp.remove(remote)
            raise
    return remote, digest


def verify_installed(client: UltimateClient, expected: str) -> tuple[bool, str]:
    """Whether the device now reports the expected version. Returns (matches, installed)."""
    installed = client.info().firmware_version
    want, have = FirmwareVersion.try_parse(expected), FirmwareVersion.try_parse(installed)
    if want is None or have is None:
        return installed == expected, installed
    return have.release == want.release, installed


def wait_for_version(
    client: UltimateClient,
    expected: str,
    *,
    timeout: float,
    interval: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[bool, str]:
    """Poll until the device answers with the expected version or ``timeout`` passes."""
    deadline = clock() + timeout
    installed = ""
    while True:
        try:
            matches, installed = verify_installed(client, expected)
            if matches:
                return True, installed
        except UltimateError:
            pass
        if clock() >= deadline:
            return False, installed
        sleep(interval)


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
