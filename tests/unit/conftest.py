"""Fixtures shared by the unit tests: a recording HTTP transport and canned answers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from u2pctl.client import UltimateClient

Responder = Callable[[httpx.Request], httpx.Response]

INFO = {
    "u2": {"product": "Ultimate II", "firmware_version": "3.11"},
    "u2p": {
        "product": "Ultimate II+",
        "firmware_version": "3.14d",
        "fpga_version": "11F",
        "hostname": "Ultimate-IIp-A1B2C3",
        "unique_id": "A1B2C3",
    },
    "u64": {"product": "Ultimate 64", "firmware_version": "3.14d", "core_version": "1.49"},
}


class Recorder:
    """An ``httpx`` transport handler that keeps every request it answers."""

    def __init__(self, responder: Responder | dict[str, Any] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self._responder = responder

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        line = f"{request.method} {request.url.raw_path.decode()}"
        if callable(self._responder):
            return self._responder(request)
        answer = (self._responder or {}).get(line, {})
        if isinstance(answer, httpx.Response):
            return answer
        return json_response(answer)

    @property
    def lines(self) -> list[str]:
        return [f"{r.method} {r.url.raw_path.decode()}" for r in self.requests]

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def client(self, **kwargs: Any) -> UltimateClient:
        return UltimateClient("device.test", http_transport=self.transport, **kwargs)


def json_response(data: dict[str, Any] | None = None, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"errors": [], **(data or {})})


@pytest.fixture(name="recorder")
def recorder_fixture() -> type[Recorder]:
    return Recorder


@pytest.fixture(name="reply")
def reply_fixture() -> Callable[..., httpx.Response]:
    return json_response


@pytest.fixture(name="info_of")
def info_of_fixture() -> dict[str, dict[str, str]]:
    return INFO
