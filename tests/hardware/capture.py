"""Collect sanitized read-only answers from a real Ultimate for the contract fixtures.

    python tests/hardware/capture.py --host 192.168.1.64 --output capture.json

Only ``GET`` requests and one UDP ident request are sent. MAC addresses, unique ids, host
names, IP addresses and secret-looking settings are replaced with placeholders before
anything is written.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from u2pctl.client import UltimateClient
from u2pctl.exceptions import UltimateError
from u2pctl.settings import is_secret

SECRET = "<redacted>"
HOSTNAME = "<hostname>"
UNIQUE_ID = "<unique-id>"
MAC = "<mac>"
IP = "<ip>"
MIN_IDENTITY_LENGTH = 4

_MAC = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}(?![0-9A-Fa-f])")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IDENTITY_KEYS = {
    "hostname": HOSTNAME,
    "host name": HOSTNAME,
    "unique_id": UNIQUE_ID,
    "unique id": UNIQUE_ID,
    "ethernet_mac": MAC,
    "wifi_mac": MAC,
}
_REPORTED_IDENTITY = ("hostname", "unique_id")


def _placeholder(key: str) -> str | None:
    if is_secret(key) or is_secret(key.replace(" ", "")):
        return SECRET
    return _IDENTITY_KEYS.get(key.lower())


def _reported_identities(node: Any, found: dict[str, str]) -> None:
    """Values the device reports as its host name or unique id, to scrub wherever they recur."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _REPORTED_IDENTITY and isinstance(value, str):
                if len(value) >= MIN_IDENTITY_LENGTH:
                    found[value] = _IDENTITY_KEYS[key]
            else:
                _reported_identities(value, found)
    elif isinstance(node, list):
        for value in node:
            _reported_identities(value, found)


def sanitize(document: Any, extra: Iterable[tuple[str, str]] = ()) -> Any:
    """A copy of ``document`` with everything that identifies the device replaced.

    ``extra`` adds ``(text, placeholder)`` pairs, such as the address the capture was
    taken from.
    """
    known: dict[str, str] = {text: mark for text, mark in extra if text}
    _reported_identities(document, known)
    ordered = sorted(known.items(), key=lambda pair: -len(pair[0]))

    def scrub(text: str) -> str:
        for value, mark in ordered:
            text = text.replace(value, mark)
        return _IPV4.sub(IP, _MAC.sub(MAC, text))

    def walk(node: Any, mark: str | None) -> Any:
        if isinstance(node, dict):
            return {
                scrub(key): walk(value, mark or _placeholder(key)) for key, value in node.items()
            }
        if isinstance(node, list):
            return [walk(value, mark) for value in node]
        if isinstance(node, str):
            return (mark if node else node) if mark else scrub(node)
        return (
            SECRET if mark == SECRET and not isinstance(node, bool) and node is not None else node
        )

    return walk(document, None)


def ident_reply(host: str, port: int = 64, timeout: float = 2.0) -> dict[str, Any] | None:
    """The device's JSON answer to one ident request, or None when it stays silent."""
    token = secrets.token_hex(8)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.sendto(b"json" + token.encode(), (host, port))
            data, _ = sock.recvfrom(4096)
            reply = json.loads(data)
        except (OSError, ValueError):
            return None
    if not isinstance(reply, dict) or reply.get("your_string") != token:
        return None
    return {**reply, "your_string": "<token>"}


def capture(
    client: UltimateClient, *, discovery_port: int = 64, timeout: float = 2.0, log: Any = None
) -> dict[str, Any]:
    """Every read-only answer, sanitized, keyed by request."""
    say = log or (lambda _message: None)
    responses: dict[str, Any] = {}

    def get(label: str, route: str, path: list[str] | None = None) -> dict[str, Any]:
        try:
            data = client.rest.call("GET", route, path=path or []).data
        except UltimateError as exc:
            data = {"capture_error": f"{type(exc).__name__}: {exc}"}
        responses[label] = data
        say(f"[{len(responses)}] GET {label}")
        return data

    get("/v1/version", "version")
    get("/v1/info", "info")
    categories = get("/v1/configs", "configs").get("categories", [])
    for category in categories:
        get(f"/v1/configs/{category}", "configs", [category])
    get("/v1/drives", "drives")
    responses["udp ident"] = ident_reply(client.host, discovery_port, timeout)
    say(f"[{len(responses)}] UDP ident")
    return sanitize(
        {"format": "u2pctl-capture", "schema_version": 1, "responses": responses},
        extra=[(client.host, "<host>")],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--host", required=True, help="address of the device")
    parser.add_argument("--password-env", help="environment variable holding the network password")
    parser.add_argument("--output", type=Path, help="file to write [default: stdout]")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--http-port", type=int, default=80)
    parser.add_argument("--discovery-port", type=int, default=64)
    args = parser.parse_args(argv)
    password = None
    if args.password_env:
        password = os.environ.get(args.password_env)
        if password is None:
            parser.error(f"environment variable {args.password_env} is not set")
    with UltimateClient(
        args.host, password=password, http_port=args.http_port, timeout=args.timeout
    ) as client:
        document = capture(
            client,
            discovery_port=args.discovery_port,
            timeout=min(args.timeout, 2.0),
            log=lambda message: print(message, file=sys.stderr),
        )
    text = json.dumps(document, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
