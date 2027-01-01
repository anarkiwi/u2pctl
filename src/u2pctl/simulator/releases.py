"""A stand-in for the upstream release repository, serving synthetic archives.

It answers a directory listing in the shape of the GitHub contents API and the archives
the listing points to. Every archive holds synthetic images from :mod:`.images`.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .images import build_image
from .servers import _Server

MEMBER_EXTENSIONS = ("u2p", "u2l", "u64", "ue2")


def build_archive(version: str) -> bytes:
    """A multi-product release archive of synthetic images for ``version``."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for extension in MEMBER_EXTENSIONS:
            bundle.writestr(f"update_v{version}.{extension}", build_image(version))
    return buffer.getvalue()


class ReleaseServer(_Server):
    def __init__(self, versions: list[str], host: str = "127.0.0.1", port: int = 0) -> None:
        self._host = host
        archives = {f"ultimate_{version}.zip": build_archive(version) for version in versions}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                name = self.path.strip("/")
                if name == "releases":
                    base = f"http://{self.headers.get('Host')}"
                    body = json.dumps(
                        [
                            {
                                "name": archive,
                                "type": "file",
                                "size": len(data),
                                "sha": hashlib.sha1(
                                    b"blob %d\0" % len(data) + data, usedforsecurity=False
                                ).hexdigest(),
                                "download_url": f"{base}/{archive}",
                            }
                            for archive, data in sorted(archives.items())
                        ]
                    ).encode()
                    kind = "application/json"
                elif name in archives:
                    body, kind = archives[name], "application/zip"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer((host, port), Handler)

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self.port}/releases"
