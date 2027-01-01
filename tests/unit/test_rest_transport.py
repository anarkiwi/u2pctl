"""Request encoding and error mapping of the REST transport."""

from __future__ import annotations

import json

import httpx
import pytest

from u2pctl.exceptions import (
    ApiError,
    AuthenticationError,
    DeviceTimeoutError,
    DeviceUnreachableError,
    ExitCode,
    ProtocolError,
    UnsupportedOperationError,
)
from u2pctl.simulator.rest import parse_target
from u2pctl.transports.rest import RestResult, RestTransport, build_target, encode_segment

JSON = {"content-type": "application/json"}
NASTY = "a+b:c/d?e&f=g%h é*"


def _transport(recorder, responder, **kwargs):
    rec = recorder(responder)
    sleeps: list[float] = []
    transport = RestTransport("device.test", transport=rec.transport, sleep=sleeps.append, **kwargs)
    return transport, rec, sleeps


def _canned(status, body=b"", headers=None):
    return lambda request: httpx.Response(status, content=body, headers=headers or {})


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("version",), "/v1/version"),
        (
            ("configs", ["Drive A Settings", "Drive Bus ID"]),
            "/v1/configs/Drive%20A%20Settings/Drive%20Bus%20ID",
        ),
        (("configs", [NASTY]), "/v1/configs/a%2Bb%3Ac%2Fd%3Fe%26f%3Dg%25h%20%C3%A9%2A"),
        (("drives", ["a"], "mount"), "/v1/drives/a:mount"),
        (("configs", (), "save_to_flash", {}), "/v1/configs:save_to_flash"),
        (
            (
                "drives",
                ["a"],
                "mount",
                {"image": "/Usb0/a b+c.d64", "type": None, "mode": "readonly"},
            ),
            "/v1/drives/a:mount?image=%2FUsb0%2Fa%20b%2Bc.d64&mode=readonly",
        ),
        (
            ("machine", (), "readmem", {"address": "D020", "length": 2}),
            "/v1/machine:readmem?address=D020&length=2",
        ),
        (("x", (), None, {"k": NASTY}), "/v1/x?k=a%2Bb%3Ac%2Fd%3Fe%26f%3Dg%25h%20%C3%A9%2A"),
        (("x", (), None, {"a": None}), "/v1/x"),
        (("x", (), None, {"zero": 0, "empty": ""}), "/v1/x?zero=0&empty="),
    ],
)
def test_build_target(args, expected):
    assert build_target(*args) == expected


def test_encode_segment_leaves_only_unreserved_characters():
    assert encode_segment("AZaz09-._~") == "AZaz09-._~"
    assert encode_segment(" /:?&=+%#") == "%20%2F%3A%3F%26%3D%2B%25%23"


@pytest.mark.parametrize("text", [NASTY, "Drive A Settings", "100% + more", "päth/ñ:1?x=y&z", "*"])
def test_firmware_style_parser_recovers_what_build_target_encoded(text):
    call = parse_target("PUT", build_target("files", [text, text], "info", {text: text}), {}, b"")
    assert (call.route, call.command) == ("files", "info")
    assert call.path == [text, text]
    assert call.args == {text: text}


def test_encoded_target_reaches_the_wire_unchanged(recorder):
    transport, rec, _ = _transport(recorder, _canned(200, b'{"errors": []}', JSON))
    transport.call("PUT", "files", path=[NASTY], command="info", params={"k": NASTY})
    assert rec.lines == [f"PUT {build_target('files', [NASTY], 'info', {'k': NASTY})}"]


def test_success_returns_the_json_object(recorder):
    transport, rec, _ = _transport(
        recorder, _canned(200, b'{"version": "0.1", "errors": []}', JSON)
    )
    result = transport.call("GET", "version")
    assert result == RestResult(200, data={"version": "0.1", "errors": []})
    assert rec.lines == ["GET /v1/version"]


@pytest.mark.parametrize(
    ("status", "body", "headers", "error", "detail"),
    [
        (403, b'{"errors": ["Forbidden."]}', JSON, AuthenticationError, "network password"),
        (403, b'{"errors": ["Not for you"]}', JSON, ApiError, "Not for you"),
        (403, b"", {}, ApiError, "HTTP 403"),
        (404, b"", {}, UnsupportedOperationError, "does not provide GET /v1/version"),
        (404, b'{"errors": ["Cannot open file"]}', JSON, ApiError, "Cannot open file"),
        (
            501,
            b'{"errors": ["Not on this architecture"]}',
            JSON,
            UnsupportedOperationError,
            "Not on",
        ),
        (200, b'{"errors": ["Invalid Drive", "again"]}', JSON, ApiError, "Invalid Drive; again"),
        (200, b'{"errors": "flat text"}', JSON, ApiError, "flat text"),
        (400, b'{"errors": []}', JSON, ApiError, "HTTP 400"),
        (500, b"<html>oops</html>", {"content-type": "text/html"}, ApiError, "HTTP 500"),
        (200, b'{ "errors" : [ ', JSON, ProtocolError, "malformed JSON"),
        (200, b"", JSON, ProtocolError, "malformed JSON"),
        (200, b'["errors"]', JSON, ProtocolError, "not an object"),
        (200, b'"text"', JSON, ProtocolError, "not an object"),
    ],
)
def test_error_mapping(recorder, status, body, headers, error, detail):
    transport, _, _ = _transport(recorder, _canned(status, body, headers))
    with pytest.raises(error, match=detail) as caught:
        transport.call("GET", "version")
    assert caught.type is error
    if error is ApiError:
        assert caught.value.status == status
        assert caught.value.operation == "GET /v1/version"


def test_api_error_carries_the_device_messages(recorder):
    transport, _, _ = _transport(recorder, _canned(400, b'{"errors": ["one", 2]}', JSON))
    with pytest.raises(ApiError) as caught:
        transport.call("PUT", "drives", path=["a"], command="mount", params={"image": "secret"})
    assert caught.value.errors == ["one", "2"]
    assert caught.value.operation == "PUT /v1/drives/a:mount"
    assert "secret" not in str(caught.value)
    assert caught.value.exit_code is ExitCode.DEVICE_ERROR


def test_status_203_without_body_is_success(recorder):
    transport, _, _ = _transport(recorder, _canned(203))
    assert transport.call("GET", "machine", command="readmem") == RestResult(203)


def test_binary_attachment_is_returned_as_content(recorder):
    headers = {"content-type": "application/octet-stream", "content-disposition": "attachment"}
    transport, _, _ = _transport(recorder, _canned(200, b"\x00\xff{", headers))
    result = transport.call("GET", "machine", command="readmem")
    assert (result.content, result.data) == (b"\x00\xff{", {})


def test_json_content_type_parameters_are_ignored(recorder):
    headers = {"content-type": "Application/JSON; charset=utf-8"}
    transport, _, _ = _transport(recorder, _canned(200, b'{"errors": [], "a": 1}', headers))
    assert transport.call("GET", "version").data["a"] == 1


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (httpx.ReadTimeout("slow"), DeviceTimeoutError),
        (httpx.ConnectTimeout("slow"), DeviceTimeoutError),
        (httpx.ConnectError("refused"), DeviceUnreachableError),
        (httpx.RemoteProtocolError("garbage"), DeviceUnreachableError),
    ],
)
@pytest.mark.parametrize(("method", "attempts"), [("GET", 3), ("PUT", 1), ("POST", 1)])
def test_only_get_is_retried(recorder, raised, error, method, attempts):
    def fail(request):
        raise raised

    transport, rec, sleeps = _transport(recorder, fail, retries=2)
    with pytest.raises(error) as caught:
        transport.call(method, "version")
    assert caught.type is error
    assert caught.value.__cause__ is raised
    assert len(rec.requests) == attempts
    assert sleeps == [0.2, 0.4][: attempts - 1]


def test_get_recovers_on_a_later_attempt(recorder):
    answers = iter([httpx.ConnectError("down"), httpx.Response(200, json={"errors": []})])

    def flaky(request):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    transport, rec, sleeps = _transport(recorder, flaky, retries=2)
    assert transport.call("GET", "version").status == 200
    assert (len(rec.requests), sleeps) == (2, [0.2])


def test_application_errors_are_not_retried(recorder):
    transport, rec, sleeps = _transport(recorder, _canned(500, b'{"errors": ["x"]}', JSON))
    with pytest.raises(ApiError):
        transport.call("GET", "version")
    assert (len(rec.requests), sleeps) == (1, [])


def test_retries_zero_means_one_attempt(recorder):
    def fail(request):
        raise httpx.ConnectError("down")

    transport, rec, sleeps = _transport(recorder, fail, retries=0)
    with pytest.raises(DeviceUnreachableError, match=r"device\.test"):
        transport.call("GET", "version")
    assert (len(rec.requests), sleeps) == (1, [])


@pytest.mark.parametrize(("password", "sent"), [("s3cret", "s3cret"), ("", None), (None, None)])
def test_password_header(recorder, password, sent):
    transport, rec, _ = _transport(
        recorder, _canned(200, b'{"errors": []}', JSON), password=password
    )
    transport.call("GET", "version")
    assert rec.requests[0].headers.get("x-password") == sent
    assert "s3cret" not in repr(transport)
    assert repr(transport) == "RestTransport(host='device.test', port=80)"


@pytest.mark.parametrize("host", ["fe80::1", "[fe80::1]"])
def test_ipv6_host_is_bracketed(recorder, host):
    rec = recorder(_canned(200, b'{"errors": []}', JSON))
    transport = RestTransport(host, port=8080, transport=rec.transport)
    transport.call("GET", "version")
    assert str(rec.requests[0].url) == "http://[fe80::1]:8080/v1/version"


def test_json_body_upload_and_timeout_are_passed_on(recorder):
    transport, rec, _ = _transport(recorder, _canned(200, b'{"errors": []}', JSON))
    transport.call("POST", "configs", json_body={"A": {"b": 1}})
    transport.call("POST", "runners", command="run_prg", upload=("my demo.prg", b"\x01\x08abc"))
    transport.call("GET", "version", timeout=42.0)
    posted, uploaded, timed = rec.requests
    assert posted.headers["content-type"] == "application/json"
    assert json.loads(posted.content) == {"A": {"b": 1}}
    assert uploaded.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert b'name="file"; filename="my demo.prg"' in uploaded.content
    assert b"application/octet-stream" in uploaded.content and b"\x01\x08abc" in uploaded.content
    assert set(timed.extensions["timeout"].values()) == {42.0}
    assert set(posted.extensions["timeout"].values()) == {5.0}


def test_close_releases_the_http_client(recorder):
    transport, _, _ = _transport(recorder, _canned(200, b'{"errors": []}', JSON))
    transport.close()
    with pytest.raises(RuntimeError):
        transport.call("PUT", "machine", command="reset")
