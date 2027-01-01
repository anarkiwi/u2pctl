"""File transfer with the Ultimate FTP server.

The server takes any user name, checks only the password, works in passive or active
mode and offers MLSD and SIZE. It has no REST, APPE, EPSV or MDTM.
"""

from __future__ import annotations

import contextlib
import ftplib
import hashlib
import os
import posixpath
import re
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import TracebackType

from ..exceptions import (
    AuthenticationError,
    ConfigurationError,
    DeviceTimeoutError,
    DeviceUnreachableError,
    TransferError,
    VerificationError,
)
from ..models import RemoteEntry

FTP_USER = "user"
BLOCK_SIZE = 64 * 1024
Progress = Callable[[int], None]

_LIST_LINE = re.compile(
    r"^(?P<kind>[-d])\S{9}\s+\d+\s+\S+\s+\S+\s+(?P<size>\d+)\s+"
    r"(?P<date>\w{3}\s+\d{1,2}\s+[\d:]{4,5})\s(?P<name>.+)$"
)


def normalize_remote(path: str) -> str:
    """An absolute device path with case preserved and ``.``/``..`` refused."""
    if not path or "\x00" in path or "\r" in path or "\n" in path:
        raise ConfigurationError(f"invalid remote path: {path!r}")
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ConfigurationError(f"remote path may not contain '.' or '..': {path!r}")
    return "/" + "/".join(parts)


WINDOWS_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"{stem}{n}" for stem in ("COM", "LPT") for n in "0123456789"]
)


def safe_local_name(name: str) -> str:
    """Accept a remote file name only if it cannot escape the download directory."""
    windows = PureWindowsPath(name)
    if (
        name in ("", ".", "..")
        or set(name) & set("/\\\x00")
        or windows.drive
        or name.rstrip(". ").split(".")[0].upper() in WINDOWS_RESERVED
    ):
        raise TransferError(f"refusing unsafe remote file name {name!r}")
    return name


def parse_list_line(line: str) -> RemoteEntry | None:
    """Parse one line of the server's ``LIST`` output."""
    match = _LIST_LINE.match(line.rstrip("\r\n"))
    if not match:
        return None
    return RemoteEntry(
        name=match["name"],
        is_dir=match["kind"] == "d",
        size=int(match["size"]),
        modified=match["date"],
    )


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class FtpTransport:
    """One FTP session. Use as a context manager."""

    def __init__(
        self, host: str, *, port: int = 21, password: str | None = None, timeout: float = 10.0
    ) -> None:
        self.host = host
        self.port = port
        self._password = password or ""
        self._timeout = timeout
        self._ftp: ftplib.FTP | None = None
        self._mlsd: bool | None = None
        self._dirs = {"/"}

    def __enter__(self) -> FtpTransport:
        ftp = ftplib.FTP(timeout=self._timeout)
        with self._errors("connect"):
            ftp.connect(self.host, self.port)
        try:
            ftp.login(FTP_USER, self._password)
        except ftplib.error_perm as exc:
            ftp.close()
            raise AuthenticationError(f"{self.host}: FTP login refused ({exc})") from exc
        except (OSError, EOFError, ftplib.Error) as exc:
            ftp.close()
            raise DeviceUnreachableError(f"{self.host}: FTP login failed: {exc}") from exc
        self._ftp = ftp
        self._dirs = {"/"}
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._ftp is not None:
            with contextlib.suppress(OSError, EOFError, ftplib.Error):
                self._ftp.quit()
            self._ftp.close()
            self._ftp = None

    @property
    def _conn(self) -> ftplib.FTP:
        if self._ftp is None:
            raise ConfigurationError("FTP session is not open")
        return self._ftp

    @contextlib.contextmanager
    def _errors(self, what: str) -> Iterator[None]:
        try:
            yield
        except TimeoutError as exc:
            raise DeviceTimeoutError(f"{self.host}: FTP {what} timed out") from exc
        except ftplib.Error as exc:
            raise TransferError(f"{self.host}: FTP {what} failed: {exc}") from exc
        except EOFError as exc:
            raise TransferError(f"{self.host}: FTP {what}: connection closed") from exc
        except OSError as exc:
            raise DeviceUnreachableError(f"{self.host}: FTP {what} failed: {exc}") from exc

    def _has_mlsd(self) -> bool:
        if self._mlsd is None:
            try:
                self._mlsd = "MLSD" in self._conn.sendcmd("FEAT").upper()
            except ftplib.Error:
                self._mlsd = False
        return self._mlsd

    def listdir(self, path: str) -> list[RemoteEntry]:
        remote = normalize_remote(path)
        entries: list[RemoteEntry] = []
        with self._errors(f"list {remote}"):
            if self._has_mlsd():
                for name, facts in self._conn.mlsd(remote):
                    entries.append(
                        RemoteEntry(
                            name=name,
                            is_dir=facts.get("type") in ("dir", "cdir", "pdir"),
                            size=int(facts.get("size", 0) or 0),
                            modified=facts.get("modify", ""),
                        )
                    )
            else:
                lines: list[str] = []
                self._conn.retrlines(f"LIST {remote}", lines.append)
                entries = [e for e in map(parse_list_line, lines) if e is not None]
        entries = sorted((e for e in entries if e.name not in (".", "..")), key=lambda e: e.name)
        self._dirs.update(posixpath.join(remote, e.name) for e in entries if e.is_dir)
        if entries:
            self._dirs.update([remote, *map(str, PurePosixPath(remote).parents)])
        return entries

    def size(self, path: str) -> int | None:
        """Size of a remote file, or None when it does not exist."""
        remote = normalize_remote(path)
        try:
            with self._errors(f"size {remote}"):
                self._conn.voidcmd("TYPE I")
                return self._conn.size(remote)
        except TransferError as exc:
            if isinstance(exc.__cause__, ftplib.error_perm):
                return None
            raise

    def is_dir(self, path: str) -> bool:
        remote = normalize_remote(path)
        if remote == "/":
            return True
        parent, name = posixpath.split(remote)
        return any(e.is_dir and e.name == name for e in self.listdir(parent))

    def mkdir(self, path: str, *, parents: bool = False) -> None:
        """Create a directory; with ``parents`` also missing ancestors, and accept existing ones.

        Directories this session has already seen are not asked about again.
        """
        remote = normalize_remote(path)
        if not parents:
            self._mkd(remote)
            return
        current = "/"
        for part in remote.split("/")[1:]:
            current = posixpath.join(current, part)
            if current in self._dirs:
                continue
            try:
                self._mkd(current)
            except TransferError:
                if not self.is_dir(current):
                    raise

    def _mkd(self, remote: str) -> None:
        with self._errors(f"mkdir {remote}"):
            self._conn.mkd(remote)
        self._dirs.add(remote)

    def remove(self, path: str) -> None:
        remote = normalize_remote(path)
        with self._errors(f"delete {remote}"):
            self._conn.delete(remote)

    def rmdir(self, path: str) -> None:
        remote = normalize_remote(path)
        with self._errors(f"rmdir {remote}"):
            self._conn.rmd(remote)
        self._dirs = {"/"}

    def rename(self, source: str, destination: str) -> None:
        with self._errors(f"rename {source}"):
            self._conn.rename(normalize_remote(source), normalize_remote(destination))
        self._dirs = {"/"}

    def download(
        self,
        remote_path: str,
        local_path: Path,
        *,
        overwrite: bool = False,
        progress: Progress | None = None,
    ) -> str:
        """Fetch a file atomically and return its SHA-256. The size is checked against SIZE."""
        remote = normalize_remote(remote_path)
        if local_path.exists() and not overwrite:
            raise TransferError(f"{local_path} exists; pass overwrite to replace it")
        expected = self.size(remote)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        handle = tempfile.NamedTemporaryFile(  # noqa: SIM115
            dir=local_path.parent, prefix=f".{local_path.name}.", suffix=".part", delete=False
        )
        temp = Path(handle.name)

        def sink(block: bytes) -> None:
            handle.write(block)
            digest.update(block)
            if progress:
                progress(len(block))

        try:
            with handle, self._errors(f"download {remote}"):
                self._conn.retrbinary(f"RETR {remote}", sink, blocksize=BLOCK_SIZE)
            received = temp.stat().st_size
            if expected is not None and received != expected:
                raise VerificationError(
                    f"{remote}: received {received} bytes, the device reports {expected}"
                )
            temp.replace(local_path)
        finally:
            temp.unlink(missing_ok=True)
        return digest.hexdigest()

    def upload(
        self,
        local_path: Path,
        remote_path: str,
        *,
        overwrite: bool = False,
        verify: bool = False,
        progress: Progress | None = None,
    ) -> str:
        """Store a file and return its SHA-256.

        The stored size is always compared. With ``verify`` the file is also read back and
        its SHA-256 compared with the local one.
        """
        remote = normalize_remote(remote_path)
        if not overwrite and self.size(remote) is not None:
            raise TransferError(f"{remote} exists on the device; pass overwrite to replace it")
        digest = hashlib.sha256()

        def tap(block: bytes) -> None:
            digest.update(block)
            if progress:
                progress(len(block))

        with local_path.open("rb") as handle, self._errors(f"upload {remote}"):
            self._conn.storbinary(f"STOR {remote}", handle, blocksize=BLOCK_SIZE, callback=tap)
        local_size = local_path.stat().st_size
        stored = self.size(remote)
        if stored != local_size:
            raise VerificationError(f"{remote}: device stored {stored} bytes of {local_size}")
        if verify and self.checksum(remote) != digest.hexdigest():
            raise VerificationError(f"{remote}: content read back differs from {local_path}")
        return digest.hexdigest()

    def checksum(self, remote_path: str) -> str:
        """SHA-256 of a remote file, computed locally from a download."""
        remote = normalize_remote(remote_path)
        digest = hashlib.sha256()
        with self._errors(f"read back {remote}"):
            self._conn.retrbinary(f"RETR {remote}", digest.update, blocksize=BLOCK_SIZE)
        return digest.hexdigest()

    def walk(
        self, path: str, listed: Callable[[], None] | None = None
    ) -> Iterator[tuple[str, RemoteEntry]]:
        """Yield ``(directory, entry)`` for every file and directory below ``path``.

        ``listed`` is called once for each directory listed.
        """
        remote = normalize_remote(path)
        entries = self.listdir(remote)
        if listed:
            listed()
        for entry in entries:
            yield remote, entry
            if entry.is_dir:
                yield from self.walk(posixpath.join(remote, entry.name), listed)

    def download_tree(
        self,
        remote_dir: str,
        local_dir: Path,
        *,
        overwrite: bool = False,
        progress: Progress | None = None,
    ) -> list[Path]:
        """Mirror a remote directory. Remote names that could leave ``local_dir`` are refused."""
        root = normalize_remote(remote_dir)
        base = local_dir.resolve()
        written: list[Path] = []
        for directory, entry in self.walk(root):
            relative = PurePosixPath(directory).relative_to(root).parts
            target = base.joinpath(*map(safe_local_name, relative), safe_local_name(entry.name))
            if not target.resolve().is_relative_to(base):
                raise TransferError(f"refusing to write outside {base}: {entry.name!r}")
            if entry.is_dir:
                target.mkdir(parents=True, exist_ok=True)
            else:
                self.download(
                    posixpath.join(directory, entry.name),
                    target,
                    overwrite=overwrite,
                    progress=progress,
                )
                written.append(target)
        return written

    def upload_tree(
        self,
        local_dir: Path,
        remote_dir: str,
        *,
        overwrite: bool = False,
        verify: bool = False,
        progress: Progress | None = None,
    ) -> list[str]:
        """Copy a local directory tree to the device, creating directories as needed."""
        root = normalize_remote(remote_dir)
        self.mkdir(root, parents=True)
        stored: list[str] = []
        for current, dirnames, filenames in os.walk(local_dir):
            dirnames.sort()
            relative = Path(current).relative_to(local_dir).as_posix()
            remote_current = root if relative == "." else posixpath.join(root, relative)
            for name in dirnames:
                self.mkdir(posixpath.join(remote_current, name), parents=True)
            for name in sorted(filenames):
                remote = posixpath.join(remote_current, name)
                self.upload(
                    Path(current) / name,
                    remote,
                    overwrite=overwrite,
                    verify=verify,
                    progress=progress,
                )
                stored.append(remote)
        return stored
