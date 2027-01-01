"""Synthetic update images for the simulator and the test suite.

These are not firmware. They follow the container layout of real update files (a chunk
header of load address, length and start address, optionally preceded by the multi-target
pre-header) and carry a text payload that names the version the simulator should report
after a simulated manual update.
"""

from __future__ import annotations

import re
import struct

SYNTHETIC_MARKER = b"U2PCTL-SYNTHETIC-FIRMWARE"
LOAD_ADDRESS = 0x03000000
MULTI_TARGET_MAGIC = bytes.fromhex("dead1541")

EXTENSIONS = {"u2": "u2r", "u2p": "u2p", "u2pl": "u2l", "u64": "u64", "u64e": "u64", "u64e2": "ue2"}
FAMILIES = {
    "u2": "Ultimate_RiscV",
    "u2p": "Ultimate_NiosII",
    "u2pl": "Ultimate RiscV",
    "u64": "U64MK1",
    "u64e": "U64MK1",
    "u64e2": "U64MK2",
}


def build_image(version: str, *, family: str | None = None, padding: int = 256) -> bytes:
    """A synthetic update image; with ``family`` it gets the multi-target pre-header."""
    payload = SYNTHETIC_MARKER + f" version={version}\n".encode() + bytes(padding)
    body = struct.pack("<III", LOAD_ADDRESS, len(payload), LOAD_ADDRESS) + payload
    if family is None:
        return body
    return MULTI_TARGET_MAGIC + family.encode().ljust(16, b"\0") + bytes(16) + body


def read_image(data: bytes) -> tuple[str | None, str]:
    """Return ``(family, version)`` of a synthetic image, or raise ValueError."""
    family: str | None = None
    if data[:4] == MULTI_TARGET_MAGIC:
        if len(data) < 36:
            raise ValueError("Invalid Update Image")
        family = data[4:20].split(b"\0")[0].decode("latin-1")
        data = data[36:]
    if len(data) < 12:
        raise ValueError("Invalid Update Image")
    _load, length, start = struct.unpack_from("<III", data)
    payload = data[12 : 12 + length]
    if len(payload) != length or not start:
        raise ValueError("Invalid Update Image")
    match = re.match(rb"U2PCTL-SYNTHETIC-FIRMWARE version=(\S+)\n", payload)
    if not match:
        raise ValueError("not a synthetic image")
    return family, match[1].decode()
