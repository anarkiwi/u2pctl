"""Mirror a directory tree between the local disk and a device, moving only what changed.

The device's FTP server has no checksum command and its clock cannot be trusted, so a
manifest kept on the local side records, for every file transferred, its SHA-256 together
with the size and time each side reported afterwards. A file is left alone while both
sides still report what the manifest recorded.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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


def load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    try:
        files = json.loads(path.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return files if isinstance(files, dict) else {}


def scan_local(root: Path) -> dict[str, Stamp]:
    """``{relative path: [size, mtime_ns]}`` of every regular file below ``root``."""
    if not root.is_dir():
        return {}
    return {
        path.relative_to(root).as_posix(): [path.stat().st_size, path.stat().st_mtime_ns]
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def scan_remote(ftp: FtpTransport, root: str) -> dict[str, Stamp]:
    """``{relative path: [size, modified]}`` of every file below ``root`` on the device."""
    base = normalize_remote(root)
    if base != "/" and not ftp.is_dir(base):
        return {}
    return {
        posixpath.relpath(posixpath.join(directory, entry.name), base): [
            entry.size,
            entry.modified,
        ]
        for directory, entry in ftp.walk(base)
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
    verify: bool
    trust_size: bool
    progress: Progress | None
    report: SyncReport = field(default_factory=SyncReport)

    def _settle(self, name: str, digest: str, done: list[str]) -> None:
        self.manifest[name] = {"sha256": digest}
        done.append(name)

    def push(self, plan: SyncPlan) -> None:
        made: set[str] = set()
        for name in plan.transfer:
            source = self.local_root.joinpath(*name.split("/"))
            target = posixpath.join(self.remote_root, name)
            size, digest = source.stat().st_size, sha256_file(source)
            record = self.manifest.get(name, {})
            if (
                name in self.remote
                and self.remote[name][0] == size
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
                    self.progress(size)
                self._settle(name, digest, self.report.adopted)
                continue
            parent = posixpath.dirname(target)
            if parent not in made:
                self.ftp.mkdir(parent, parents=True)
                made.add(parent)
            self.ftp.upload(
                source, target, overwrite=True, verify=self.verify, progress=self.progress
            )
            self._settle(name, digest, self.report.transferred)
        for name in plan.delete:
            self.ftp.remove(posixpath.join(self.remote_root, name))
            self.manifest.pop(name, None)
            self.report.deleted.append(name)

    def pull(self, plan: SyncPlan) -> None:
        for name in plan.transfer:
            target = _local_path(self.local_root, name)
            if (
                self.trust_size
                and target.is_file()
                and target.stat().st_size == self.remote[name][0]
            ):
                self._settle(name, sha256_file(target), self.report.adopted)
                continue
            digest = self.ftp.download(
                posixpath.join(self.remote_root, name),
                target,
                overwrite=True,
                progress=self.progress,
            )
            self._settle(name, digest, self.report.transferred)
        for name in plan.delete:
            _local_path(self.local_root, name).unlink()
            self.manifest.pop(name, None)
            self.report.deleted.append(name)

    def record(self) -> None:
        """Store what both sides now report for every file this run settled."""
        try:
            local = scan_local(self.local_root)
            remote = scan_remote(self.ftp, self.remote_root)
        except UltimateError:
            local, remote = {}, {}
        for name in self.report.transferred + self.report.adopted:
            if name in local and name in remote:
                self.manifest[name].update(local=local[name], remote=remote[name])
            else:
                self.manifest.pop(name, None)


def apply_plan(
    ftp: FtpTransport,
    plan: SyncPlan,
    local_root: Path,
    remote_root: str,
    manifest_file: Path,
    *,
    verify: bool = False,
    trust_size: bool = False,
    progress: Progress | None = None,
) -> SyncReport:
    """Carry out a plan and update the manifest.

    The manifest is written even when a transfer fails, so finished files are not sent
    again. A file whose state could not be recorded is simply transferred next time.
    With ``trust_size`` a file present on both sides with the same size is recorded as
    identical without comparing its content.
    """
    root = normalize_remote(remote_root)
    run = _Run(
        ftp,
        local_root,
        root,
        scan_remote(ftp, root),
        load_manifest(manifest_file),
        verify,
        trust_size,
        progress,
    )
    try:
        (run.push if plan.push else run.pull)(plan)
    finally:
        run.record()
        atomic_write(manifest_file, json.dumps({"files": run.manifest}, indent=1))
    return run.report
