"""Mirror a directory tree between the local disk and a device, moving only what changed.

The device's FTP server has no checksum command and its clock cannot be trusted, so a
manifest kept on the local side records, for every file transferred, its SHA-256 together
with the size and time each side reported afterwards. A file is left alone while both
sides still report what the manifest recorded. Changes to the manifest are appended to a
journal as they happen and folded into it when a run ends, so a killed run keeps them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import posixpath
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from .backup import atomic_write
from .exceptions import TransferError, UltimateError
from .firmware import state_dir
from .transports.ftp import FtpTransport, normalize_remote, safe_local_name, sha256_file

Stamp = list[Any]
Progress = Callable[[int], None]


@dataclass
class SyncPlan:
    """What a sync would do. Paths are relative to the two roots, with ``/`` separators."""

    push: bool
    transfer: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    delete: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    transfer_bytes: int = 0


@dataclass
class SyncReport:
    transferred: list[str] = field(default_factory=list)
    adopted: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)


def manifest_path(identity: str, local_root: Path, remote_root: str) -> Path:
    key = "\n".join((identity, str(local_root.resolve()), normalize_remote(remote_root)))
    return state_dir() / "sync" / f"{hashlib.sha256(key.encode()).hexdigest()[:20]}.json"


def _journal_path(path: Path) -> Path:
    return path.with_suffix(".journal")


def load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    try:
        files = json.loads(path.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError):
        files = {}
    if not isinstance(files, dict):
        files = {}
    with (
        contextlib.suppress(OSError, ValueError, TypeError),
        _journal_path(path).open(encoding="utf-8") as journal,
    ):
        for line in journal:
            name, record = json.loads(line)
            if record is None:
                files.pop(name, None)
            else:
                files[name] = record
    return files


def _compact(path: Path, files: dict[str, dict[str, Any]]) -> None:
    atomic_write(path, json.dumps({"files": files}, indent=1))
    _journal_path(path).unlink(missing_ok=True)


def _stamp(path: Path) -> Stamp:
    status = path.stat()
    return [status.st_size, status.st_mtime_ns]


def scan_local(root: Path) -> dict[str, Stamp]:
    """``{relative path: [size, mtime_ns]}`` of every regular file below ``root``."""
    if not root.is_dir():
        return {}
    return {
        path.relative_to(root).as_posix(): _stamp(path)
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def scan_remote(
    ftp: FtpTransport, root: str, listed: Callable[[], None] | None = None
) -> dict[str, Stamp]:
    """``{relative path: [size, modified]}`` of every file below ``root`` on the device.

    ``listed`` is called once for each directory listed.
    """
    base = normalize_remote(root)
    if base != "/" and not ftp.is_dir(base):
        return {}
    return {
        posixpath.relpath(posixpath.join(directory, entry.name), base): [
            entry.size,
            entry.modified,
        ]
        for directory, entry in ftp.walk(base, listed)
        if not entry.is_dir
    }


def make_plan(
    local: dict[str, Stamp],
    remote: dict[str, Stamp],
    manifest: dict[str, dict[str, Any]],
    *,
    push: bool,
    delete: bool = False,
) -> SyncPlan:
    """Decide per file: it is unchanged only if both sides still match the manifest."""
    source, destination = (local, remote) if push else (remote, local)
    plan = SyncPlan(push=push)
    for name in sorted(source):
        record = manifest.get(name, {})
        settled = (
            name in destination
            and remote[name][1] != ""
            and record.get("local") == local[name]
            and record.get("remote") == remote[name]
        )
        (plan.unchanged if settled else plan.transfer).append(name)
    plan.transfer_bytes = sum(source[name][0] for name in plan.transfer)
    orphans = sorted(set(destination) - set(source))
    (plan.delete if delete else plan.extra).extend(orphans)
    return plan


def _local_path(root: Path, name: str) -> Path:
    base = root.resolve()
    target = base.joinpath(*map(safe_local_name, name.split("/")))
    if not target.resolve().is_relative_to(base):
        raise TransferError(f"refusing to write outside {base}: {name!r}")
    return target


@dataclass
class _Run:
    ftp: FtpTransport
    local_root: Path
    remote_root: str
    remote: dict[str, Stamp]
    manifest: dict[str, dict[str, Any]]
    journal: TextIO
    verify: bool
    trust_size: bool
    progress: Progress | None
    file_done: Callable[[], None] | None
    report: SyncReport = field(default_factory=SyncReport)
    unstamped: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)

    def _store(self, name: str, record: dict[str, Any] | None) -> None:
        if record is not None:
            self.manifest[name] = record
        elif self.manifest.pop(name, None) is None:
            return
        self.journal.write(json.dumps([name, record]) + "\n")
        self.journal.flush()

    def _done(self, name: str, done: list[str]) -> None:
        done.append(name)
        if self.file_done:
            self.file_done()

    def _stamp_directory(self, parent: str) -> None:
        """Record the uploads into ``parent`` with what one listing of it reports."""
        files = self.unstamped.pop(parent, None)
        if not files:
            return
        entries = {
            entry.name: [entry.size, entry.modified]
            for entry in self.ftp.listdir(posixpath.join(self.remote_root, parent))
            if not entry.is_dir
        }
        for name, record in files.items():
            if stamp := entries.get(posixpath.basename(name)):
                self._store(name, {**record, "remote": stamp})

    def stamp_remaining(self) -> None:
        with contextlib.suppress(UltimateError):
            for parent in list(self.unstamped):
                self._stamp_directory(parent)

    def push(self, plan: SyncPlan) -> None:
        pending = Counter(map(posixpath.dirname, plan.transfer))
        for name in plan.transfer:
            parent = posixpath.dirname(name)
            self._push_file(name, parent)
            pending[parent] -= 1
            if not pending[parent]:
                with contextlib.suppress(UltimateError):
                    self._stamp_directory(parent)
        for name in plan.delete:
            self.ftp.remove(posixpath.join(self.remote_root, name))
            self._store(name, None)
            self.report.deleted.append(name)

    def _push_file(self, name: str, parent: str) -> None:
        source = self.local_root.joinpath(*name.split("/"))
        target = posixpath.join(self.remote_root, name)
        local, digest = _stamp(source), sha256_file(source)
        record = self.manifest.get(name, {})
        if (
            name in self.remote
            and self.remote[name][0] == local[0]
            and (
                self.trust_size
                or digest
                == (
                    record.get("sha256")
                    if record.get("remote") == self.remote[name]
                    else self.ftp.checksum(target)
                )
            )
        ):
            if self.progress:
                self.progress(local[0])
            self._store(name, {"sha256": digest, "local": local, "remote": self.remote[name]})
            self._done(name, self.report.adopted)
            return
        self._store(name, None)
        self.ftp.mkdir(posixpath.dirname(target), parents=True)
        self.ftp.upload(source, target, overwrite=True, verify=self.verify, progress=self.progress)
        self.unstamped.setdefault(parent, {})[name] = {"sha256": digest, "local": local}
        self._done(name, self.report.transferred)

    def pull(self, plan: SyncPlan) -> None:
        for name in plan.transfer:
            target = _local_path(self.local_root, name)
            if (
                self.trust_size
                and target.is_file()
                and target.stat().st_size == self.remote[name][0]
            ):
                digest, done = sha256_file(target), self.report.adopted
            else:
                digest = self.ftp.download(
                    posixpath.join(self.remote_root, name),
                    target,
                    overwrite=True,
                    progress=self.progress,
                )
                done = self.report.transferred
            self._store(
                name, {"sha256": digest, "local": _stamp(target), "remote": self.remote[name]}
            )
            self._done(name, done)
        for name in plan.delete:
            _local_path(self.local_root, name).unlink()
            self._store(name, None)
            self.report.deleted.append(name)


def apply_plan(
    ftp: FtpTransport,
    plan: SyncPlan,
    local_root: Path,
    remote_root: str,
    manifest_file: Path,
    *,
    remote: dict[str, Stamp] | None = None,
    verify: bool = False,
    trust_size: bool = False,
    progress: Progress | None = None,
    file_done: Callable[[], None] | None = None,
) -> SyncReport:
    """Carry out a plan and update the manifest.

    ``remote`` is the scan the plan was made from; without it the device is scanned.
    Finished files are recorded as the run goes, so they are not sent again after a
    failure or an interruption. A file whose state could not be recorded is compared
    again next time. With ``trust_size`` a file present on both sides with the same size
    is recorded as identical without comparing its content.
    """
    root = normalize_remote(remote_root)
    if remote is None:
        remote = scan_remote(ftp, root)
    manifest = load_manifest(manifest_file)
    _compact(manifest_file, manifest)
    try:
        with _journal_path(manifest_file).open("a", encoding="utf-8") as journal:
            run = _Run(
                ftp,
                local_root,
                root,
                remote,
                manifest,
                journal,
                verify,
                trust_size,
                progress,
                file_done,
            )
            try:
                (run.push if plan.push else run.pull)(plan)
            except Exception:
                run.stamp_remaining()
                raise
    finally:
        _compact(manifest_file, manifest)
    return run.report
