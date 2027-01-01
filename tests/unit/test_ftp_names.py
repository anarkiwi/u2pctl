"""Path and file-name safety and LIST parsing of the FTP transport."""

from __future__ import annotations

import hashlib

import pytest

from u2pctl.exceptions import ConfigurationError, TransferError
from u2pctl.models import RemoteEntry
from u2pctl.transports.ftp import (
    normalize_remote,
    parse_list_line,
    safe_local_name,
    sha256_file,
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/Usb0/Games/a.d64", "/Usb0/Games/a.d64"),
        ("Usb0/a", "/Usb0/a"),
        ("\\Usb0\\dir\\x.prg", "/Usb0/dir/x.prg"),
        ("//Usb0//a b/", "/Usb0/a b"),
        ("/", "/"),
        ("/Usb0/..hidden/a...b", "/Usb0/..hidden/a...b"),
    ],
)
def test_normalize_remote(path, expected):
    assert normalize_remote(path) == expected


@pytest.mark.parametrize(
    "path", ["", "a\x00b", "a\nb", "a\rb", "/a/../b", "..", "./a", "/Usb0/.", "\\..\\Flash"]
)
def test_normalize_remote_rejects(path):
    with pytest.raises(ConfigurationError):
        normalize_remote(path)


@pytest.mark.parametrize("name", ["demo disk.d64", "a..b", ".hidden", "CONSOLE.prg", "über.sid"])
def test_safe_local_name_accepts(name):
    assert safe_local_name(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "../evil",
        "a/b",
        "a\\b",
        "/etc/passwd",
        "a\x00b",
        "C:evil",
        "C:\\evil",
        "CON",
        "con",
        "nul.txt",
        "COM1",
        "LPT1.d64",
        "aux",
    ],
)
def test_safe_local_name_rejects(name):
    with pytest.raises(TransferError, match="unsafe remote file name"):
        safe_local_name(name)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            f"-rw-rw-rw-   1 user     ftp  {174848:11d} Jan 01 12:00 name with spaces",
            RemoteEntry("name with spaces", False, 174848, "Jan 01 12:00"),
        ),
        (
            f"-rw-rw-rw-   1 user     ftp  {12:11d} Dec 31 {1999:5d} old  file.prg\r\n",
            RemoteEntry("old  file.prg", False, 12, "Dec 31  1999"),
        ),
        (
            f"drw-rw-rw-   1 user     ftp  {0:11d} Feb 29 23:59 Usb0",
            RemoteEntry("Usb0", True, 0, "Feb 29 23:59"),
        ),
        (
            f"-rw-rw-rw-   1 user     ftp  {4294967295:11d} Jun 15 08:30 -rw- 1 2 3",
            RemoteEntry("-rw- 1 2 3", False, 4294967295, "Jun 15 08:30"),
        ),
    ],
)
def test_parse_list_line(line, expected):
    assert parse_list_line(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "",
        "total 12",
        "Internal Error",
        "lrwxrwxrwx   1 user     ftp            4 Jan 01 12:00 link",
        "-rw-rw-rw-   1 user     ftp          abc Jan 01 12:00 name",
        "-rw-rw-rw-   1 user     ftp            4 Jan 01 12:00",
        "type=file;size=4;modify=20240101120000; name",
    ],
)
def test_parse_list_line_rejects(line):
    assert parse_list_line(line) is None


def test_sha256_file(tmp_path):
    path = tmp_path / "blob"
    path.write_bytes(b"ultimate" * 10000)
    assert sha256_file(path) == hashlib.sha256(b"ultimate" * 10000).hexdigest()
