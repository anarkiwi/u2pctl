"""The Ultimate REST API: ``/v1/<route>/<path>:<command>?<arguments>`` over HTTP."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from ..exceptions import (
    ApiError,
    AuthenticationError,
    DeviceTimeoutError,
    DeviceUnreachableError,
    ProtocolError,
    UnsupportedOperationError,
)

log = logging.getLogger(__name__)

FORBIDDEN_MESSAGE = "Forbidden."
HTTP_NO_ATTACHMENT = 203
_RETRY_BACKOFF = 0.2


def encode_segment(text: str) -> str:
    """Percent-encode one path element or query value.

    The firmware splits the raw URL on ``?``, ``:`` and ``/`` before decoding, and decodes
    ``+`` as a space, so every reserved character has to be escaped.
    """
    return quote(text, safe="")


def build_target(
    route: str,
    path: Sequence[str] = (),
    command: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> str:
    """Build the request target of one API call."""
    target = "/v1/" + route
    for element in path:
        target += "/" + encode_segment(element)
    if command:
        target += ":" + command
    pairs = [(k, v) for k, v in (params or {}).items() if v is not None]
    if pairs:
        target += "?" + "&".join(f"{encode_segment(k)}={encode_segment(str(v))}" for k, v in pairs)
    return target


@dataclass(frozen=True)
class RestResult:
    """A successful API answer: the JSON object, or a binary attachment."""

    status: int
    data: dict[str, Any] = field(default_factory=dict)
    content: bytes = b""


class RestTransport:
    """Sends API calls to one device and turns failures into typed exceptions."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 80,
        password: str | None = None,
        timeout: float = 5.0,
        retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.host = host
        self.port = port
        self.retries = retries
        self._sleep = sleep
        headers = {"X-Password": password} if password else {}
        self._client = httpx.Client(
            base_url=f"http://{_bracket(host)}:{port}",
            headers=headers,
            timeout=timeout,
            transport=transport,
            trust_env=False,
        )

    def __repr__(self) -> str:
        return f"RestTransport(host={self.host!r}, port={self.port})"

    def close(self) -> None:
        self._client.close()

    def call(
        self,
        method: str,
        route: str,
        *,
        path: Sequence[str] = (),
        command: str | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        upload: tuple[str, bytes] | None = None,
        timeout: float | None = None,
    ) -> RestResult:
        """Perform one call. Only ``GET`` is retried; nothing that changes state is."""
        target = build_target(route, path, command, params)
        operation = f"{method} {build_target(route, path, command)}"
        kwargs: dict[str, Any] = {}
        if json_body is not None:
            kwargs["json"] = json_body
        if upload is not None:
            kwargs["files"] = {"file": (upload[0], upload[1], "application/octet-stream")}
        if timeout is not None:
            kwargs["timeout"] = timeout
        attempts = 1 + (self.retries if method == "GET" else 0)
        for attempt in range(attempts):
            log.debug("%s attempt %d", operation, attempt + 1)
            try:
                response = self._client.request(method, target, **kwargs)
            except httpx.TimeoutException as exc:
                error: Exception = DeviceTimeoutError(f"{self.host}: {operation} timed out")
                error.__cause__ = exc
            except httpx.TransportError as exc:
                error = DeviceUnreachableError(f"{self.host}: {operation} failed: {exc}")
                error.__cause__ = exc
            else:
                return self._interpret(response, operation)
            if attempt + 1 < attempts:
                self._sleep(_RETRY_BACKOFF * 2**attempt)
        raise error

    def _interpret(self, response: httpx.Response, operation: str) -> RestResult:
        status = response.status_code
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            if status == HTTP_NO_ATTACHMENT:
                return RestResult(status)
            if response.is_success:
                return RestResult(status, content=response.content)
            if status == httpx.codes.NOT_FOUND:
                raise UnsupportedOperationError(
                    f"{self.host}: this firmware does not provide {operation}"
                )
            raise ApiError(status, [], operation)
        try:
            data = json.loads(response.content)
        except ValueError as exc:
            raise ProtocolError(f"{self.host}: {operation} returned malformed JSON") from exc
        if not isinstance(data, dict):
            raise ProtocolError(f"{self.host}: {operation} returned JSON that is not an object")
        raw_errors = data.get("errors", [])
        errors = [str(e) for e in raw_errors] if isinstance(raw_errors, list) else [str(raw_errors)]
        if status == httpx.codes.FORBIDDEN and errors == [FORBIDDEN_MESSAGE]:
            raise AuthenticationError(
                f"{self.host}: network password missing or wrong (set one with password_env)"
            )
        if status == httpx.codes.NOT_IMPLEMENTED:
            raise UnsupportedOperationError(f"{self.host}: {operation}: {'; '.join(errors)}")
        if errors or not response.is_success:
            raise ApiError(status, errors, operation)
        return RestResult(status, data=data)


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host
