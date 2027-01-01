"""Simulator-only controls, on their own port: nothing here exists on a real device."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .servers import _Server
from .state import DeviceState, Fault

FAULTS = {
    "http_timeout": "the matching REST call never answers",
    "http_status": "the matching REST call fails; params: status, errors",
    "http_app_error": "the matching REST call answers 200 with errors; params: errors",
    "http_malformed_json": "the matching REST call answers with truncated JSON",
    "http_missing_endpoint": "the matching REST call is not registered (bare 404)",
    "config_reject": "the matching 'Category/Item' refuses every value",
    "reboot_after": "the device loses power after the next REST call",
    "reboot_downtime": "machine:reboot takes the network down; params: seconds",
    "udp_silent": "ident requests get no answer",
    "udp_truncated": "ident replies are cut in half",
    "ftp_fail_transfer": "the matching RETR/STOR ends with 426",
    "ftp_interrupt": "the matching RETR/STOR drops both connections mid-transfer",
    "ftp_storage_full": "the matching STOR ends with 452",
    "ftp_corrupt_store": "the matching STOR stores altered content",
    "ftp_corrupt_read": "the matching RETR sends altered content",
    "firmware_mismatch": "a simulated update installs params.version instead of the image's",
}


def execute(state: DeviceState, action: str, body: dict[str, Any]) -> dict[str, Any]:
    """Run one control action and return the new state snapshot."""
    if action == "fault":
        name = str(body.get("name", ""))
        if name not in FAULTS:
            raise ValueError(f"unknown fault {name!r}; known: {', '.join(sorted(FAULTS))}")
        with state.lock:
            state.faults.append(
                Fault(
                    name,
                    str(body.get("match", "")),
                    body.get("count"),
                    dict(body.get("params", {})),
                )
            )
    elif action == "clear-faults":
        with state.lock:
            state.faults.clear()
    elif action == "power":
        wanted = body.get("state")
        if wanted not in ("on", "off", "cycle"):
            raise ValueError("power state must be on, off or cycle")
        if wanted in ("off", "cycle"):
            state.power_off()
        if wanted in ("on", "cycle"):
            state.power_on()
    elif action == "update-start":
        popup = state.start_update(str(body.get("path", "")))
        if popup:
            raise ValueError(f"the device refused the update: {popup}")
    elif action == "update-finish":
        state.finish_update(flash=bool(body.get("flash", True)))
    elif action != "state":
        raise ValueError(f"unknown control action {action!r}")
    return state.snapshot()


class ControlServer(_Server):
    def __init__(self, state: DeviceState, host: str, port: int) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                    result, status = execute(state, self.path.strip("/"), body), 200
                except ValueError as exc:
                    result, status = {"error": str(exc)}, 400
                payload = json.dumps(result).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _answer

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = True


class SimControl:
    """Client of a simulator's control port."""

    def __init__(self, port: int, host: str = "127.0.0.1", timeout: float = 10.0) -> None:
        self.url = f"http://{host}:{port}"
        self.timeout = timeout

    def call(self, action: str, **body: Any) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.url}/{action}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return dict(json.load(response))
        except urllib.error.HTTPError as exc:
            raise ValueError(json.load(exc).get("error", str(exc))) from exc

    def state(self) -> dict[str, Any]:
        return self.call("state")

    def fault(self, name: str, *, match: str = "", count: int | None = None, **params: Any) -> None:
        self.call("fault", name=name, match=match, count=count, params=params)

    def clear_faults(self) -> None:
        self.call("clear-faults")

    def power(self, state: str) -> None:
        self.call("power", state=state)

    def complete_update(self, path: str, *, flash: bool = True) -> dict[str, Any]:
        """Do by hand what a person does at the C64: run the update file and confirm."""
        self.call("update-start", path=path)
        return self.call("update-finish", flash=flash)
