"""The REST API of a simulated device, as a function from request to response.

Request parsing follows the firmware: the target is cut at ``?``, then ``:``, then ``/``
before any percent-decoding, ``+`` decodes to a space, and names in the path are matched
as case-blind ``*``/``?`` patterns.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import HTTP
from typing import Any

from .state import U64_MODELS, DeviceState, version_tuple

API_VERSION = "0.1"
MAX_CONFIG_BODY = 32768
IMAGE_TYPES = ("d64", "g64", "d71", "g71", "d81")
MOUNT_MODES = ("readwrite", "readonly", "unlinked")
DRIVE_TYPES = ("1541", "1571", "1581")


@dataclass
class Response:
    status: int
    body: bytes = b""
    content_type: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    hang: bool = False


@dataclass
class Call:
    method: str
    route: str
    command: str
    path: list[str]
    args: dict[str, str]
    headers: dict[str, str]
    body: bytes

    @property
    def name(self) -> str:
        return f"{self.method} {self.route}:{self.command}"

    @property
    def full_path(self) -> str:
        return "/".join(self.path)


def url_decode(text: str) -> str:
    out = bytearray()
    raw = text.encode("latin-1", errors="replace")
    index = 0
    while index < len(raw):
        char = raw[index : index + 1]
        if char == b"%" and re.fullmatch(rb"[0-9A-Fa-f]{2}", raw[index + 1 : index + 3]):
            out.append(int(raw[index + 1 : index + 3], 16))
            index += 3
            continue
        out += b" " if char == b"+" else char
        index += 1
    return out.decode("utf-8", errors="replace")


def pattern_match(pattern: str, fixed: str) -> bool:
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, fixed, re.IGNORECASE | re.DOTALL) is not None


def parse_target(method: str, target: str, headers: dict[str, str], body: bytes) -> Call | None:
    target = target.removeprefix("/")
    version, slash, rest = target.partition("/")
    if not slash or version != "v1":
        return None
    rest, _, query = rest.partition("?")
    rest, _, command = rest.partition(":")
    route_name, _, path = rest.partition("/")
    args: dict[str, str] = {}
    for pair in filter(None, query.split("&")):
        name, _, value = pair.partition("=")
        args[url_decode(name)] = url_decode(value)
    parts = [url_decode(p) for p in path.split("/")] if path else []
    return Call(method, route_name, command or "none", parts, args, headers, body)


def json_response(status: int, data: dict[str, Any], errors: list[str]) -> Response:
    text = json.dumps({**data, "errors": errors}, indent=2)
    return Response(status, text.encode(), "application/json")


def error(status: int, message: str, data: dict[str, Any] | None = None) -> Response:
    return json_response(status, data or {}, [message])


def ok(data: dict[str, Any] | None = None) -> Response:
    return json_response(200, data or {}, [])


def attachment_name(call: Call) -> tuple[str, bytes] | None:
    """The uploaded file of a POST: a multipart part, or the raw body."""
    if not call.body:
        return None
    content_type = call.headers.get("content-type", "")
    if content_type.lower().startswith("multipart/form-data"):
        message = BytesParser(policy=HTTP).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + call.body
        )
        for part in message.iter_parts():
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return part.get_filename() or "upload.bin", payload
        return None
    match = re.search(r'filename="?([^";]+)', call.headers.get("content-disposition", ""))
    return (match[1] if match else "upload.bin"), call.body


Handler = Callable[[DeviceState, Call], Response]
ROUTES: dict[tuple[str, str, str], tuple[Handler, dict[str, bool], bool]] = {}


def route(
    method: str, name: str, command: str = "none", *, body: bool = False, **params: bool
) -> Callable[[Handler], Handler]:
    def register(func: Handler) -> Handler:
        ROUTES[(method, name, command)] = (func, params, body)
        return func

    return register


def handle(
    state: DeviceState, method: str, target: str, headers: dict[str, str], body: bytes
) -> Response:
    """Answer one HTTP request the way the firmware's dispatcher does."""
    headers = {k.lower(): v for k, v in headers.items()}
    call = parse_target(method, target, headers, body)
    entry = ROUTES.get((call.method, call.route, call.command)) if call else None
    with state.lock:
        state.request_count += 1
        if call is None or entry is None or state.take_fault("http_missing_endpoint", call.name):
            return Response(404)
        if state.password and headers.get("x-password") != state.password:
            return error(403, "Forbidden.")
        if state.take_fault("http_timeout", call.name):
            return Response(0, hang=True)
        if fault := state.take_fault("http_status", call.name):
            return json_response(
                int(fault.params.get("status", 500)),
                {},
                list(fault.params.get("errors", ["Generic Error"])),
            )
        if fault := state.take_fault("http_app_error", call.name):
            return json_response(200, {}, list(fault.params.get("errors", ["Generic Error"])))
        if state.take_fault("http_malformed_json", call.name):
            return Response(200, b'{ "errors" : [ ', "application/json")
        func, params, needs_body = entry
        if needs_body and not call.body:
            return error(412, "Expected Body, but got none.")
        problems = [
            f"Function {call.command} does not have parameter {k}"
            for k in call.args
            if k not in params
        ]
        problems += [
            f"Function {call.command} requires parameter {k}"
            for k, required in params.items()
            if required and k not in call.args
        ]
        if problems:
            return json_response(400, {}, problems)
        response: Response = func(state, call)
        if state.take_fault("reboot_after"):
            state.power_off()
        return response


@route("GET", "version")
def _version(state: DeviceState, call: Call) -> Response:
    return ok({"version": API_VERSION})


@route("GET", "info")
def _info(state: DeviceState, call: Call) -> Response:
    data = {"product": state.product, "firmware_version": state.firmware}
    if version_tuple(state.firmware) >= (3, 15):
        data["git_commit_hash"] = state.git_commit_hash
    data["fpga_version"] = state.fpga_version
    if state.model in U64_MODELS:
        data["core_version"] = state.core_version
    data["hostname"] = state.hostname
    if state.unique_id:
        data["unique_id"] = state.unique_id
    if version_tuple(state.firmware) >= (3, 15):
        data["ethernet_mac"] = state.ethernet_mac
    return ok(data)


def _describe(definition: dict[str, Any], current: Any) -> dict[str, Any]:
    detail: dict[str, Any] = {"current": current}
    kind = definition["kind"]
    if kind == "enum":
        detail["values"] = definition["values"]
    elif kind == "value":
        detail.update(min=definition["min"], max=definition["max"], format=definition["format"])
    elif kind == "strfunc":
        detail["presets"] = definition["presets"]
    detail["default"] = definition["default"]
    return detail


@route("GET", "configs")
def _configs_get(state: DeviceState, call: Call) -> Response:
    if not call.path:
        return ok({"categories": list(state.catalogue)})
    data: dict[str, Any] = {}
    for category, items in state.catalogue.items():
        if not pattern_match(call.path[0], category):
            continue
        if len(call.path) < 2:
            data[category] = dict(state.current[category])
        else:
            data[category] = {
                item: _describe(definition, state.current[category][item])
                for item, definition in items.items()
                if pattern_match(call.path[1], item)
            }
    if not data and version_tuple(state.firmware) >= (3, 16):
        return error(404, f"No configuration category matches '{call.path[0]}'.")
    return ok(data)


def _set_item(state: DeviceState, category: str, item: str, text: str) -> str | None:
    """Apply one value; return the firmware's error text when it is refused."""
    definition = state.catalogue[category][item]
    if state.take_fault("config_reject", f"{category}/{item}"):
        return f"Value '{text}' is not a valid choice for item {item}"
    kind = definition["kind"]
    if kind == "value":
        try:
            number = int(text, 0)
        except ValueError:
            number = 0
        if not definition["min"] <= number <= definition["max"]:
            return (
                f"Value {number} is outside of the allowable range "
                f"({definition['min']}-{definition['max']})"
            )
        state.current[category][item] = number
    elif kind == "enum":
        for choice in definition["values"]:
            if choice.lower() == text.lower():
                state.current[category][item] = choice
                break
        else:
            return f"Value '{text}' is not a valid choice for item {item}"
    else:
        state.current[category][item] = text
    return None


@route("PUT", "configs", value=False)
def _configs_put(state: DeviceState, call: Call) -> Response:
    value = call.args.get("value")
    if value is not None and len(call.path) != 2:
        return error(
            400,
            "When using the 'value' argument, the path should have two elements; "
            "the config category and the config item name. Given: '" + call.full_path + "'",
        )
    if value is None and len(call.path) != 3:
        return error(
            400,
            "When not using the 'value' argument, the path should have three elements; "
            "the config category and the config item name, followed by the setting. Given: '"
            + call.full_path
            + "'",
        )
    if value is None:
        value = call.path[2]
    category = next((c for c in state.catalogue if pattern_match(call.path[0], c)), None)
    if category is None:
        return error(404, f"There is no config category that matches '{call.path[0]}'")
    item = next((i for i in state.catalogue[category] if pattern_match(call.path[1], i)), None)
    if item is None:
        return error(
            404, f"Item '{call.path[1]}' not found in this configuration category [{category}]."
        )
    problem = _set_item(state, category, item, value)
    return error(400, problem) if problem else ok()


def _literal_problem(item: str, value: Any) -> str | None:
    if isinstance(value, dict | list):
        return f"Value given for '{item}' should be a literal."
    if isinstance(value, bool):
        return f"Value given for '{item}' cannot be of type boolean."
    if value is None or isinstance(value, float):
        return f"Value given for '{item}' should be a string or an integer."
    return None


@route("POST", "configs", body=True)
def _configs_post(state: DeviceState, call: Call) -> Response:
    if call.headers.get("content-type", "").lower() != "application/json":
        return error(400, "Content type should be 'application/json'.")
    if len(call.body) > MAX_CONFIG_BODY:
        return error(500, "Could not buffer attachment.")
    try:
        root = json.loads(call.body)
    except ValueError:
        return error(400, "JSON content could not be parsed. Error: -1")
    if not isinstance(root, dict):
        return error(400, "Root is not an object.")
    errors: list[str] = []
    for category, items in root.items():
        if category not in state.catalogue:
            errors.append(f"'{category}' is not a valid configuration category name.")
        elif not isinstance(items, dict):
            errors.append(f"Element '{category}' should be an object.")
        else:
            for item, value in items.items():
                if item not in state.catalogue[category]:
                    errors.append(f"'{item}' is not a valid item name in category '{category}'.")
                elif problem := _literal_problem(item, value) or _set_item(
                    state, category, item, str(value)
                ):
                    errors.append(problem)
    return json_response(400 if errors else 200, {}, errors)


def _store_command(state: DeviceState, call: Call, key: str | None, action: Any) -> Response:
    if len(call.path) > 1:
        return error(400, "Path depth exceeds 1.")
    touched = [c for c in state.catalogue if not call.path or pattern_match(call.path[0], c)]
    done = [c for c in touched if action(c)]
    return ok({key: done} if key and (call.path or key == "written") else {})


@route("PUT", "configs", "save_to_flash")
def _configs_save(state: DeviceState, call: Call) -> Response:
    def save(category: str) -> bool:
        stale = state.current[category] != state.flash[category]
        state.flash[category] = copy.deepcopy(state.current[category])
        return stale

    return _store_command(state, call, "written", save)


@route("PUT", "configs", "load_from_flash")
def _configs_load(state: DeviceState, call: Call) -> Response:
    def load(category: str) -> bool:
        state.current[category] = copy.deepcopy(state.flash[category])
        return True

    return _store_command(state, call, "loaded", load)


@route("PUT", "configs", "reset_to_default")
def _configs_reset(state: DeviceState, call: Call) -> Response:
    def reset(category: str) -> bool:
        for item, definition in state.catalogue[category].items():
            state.current[category][item] = definition["default"]
        return True

    return _store_command(state, call, "reset", reset)


@route("GET", "drives")
def _drives(state: DeviceState, call: Call) -> Response:
    drives = []
    for letter, drive in state.drives.items():
        settings = state.current[f"Drive {letter.upper()} Settings"]
        kind = drive.mode or settings["Drive Type"]
        drives.append(
            {
                letter: {
                    "enabled": drive.enabled,
                    "bus_id": settings["Drive Bus ID"],
                    "type": kind,
                    "rom": drive.rom_override or settings[f"ROM for {kind} mode"],
                    "image_file": drive.image_file,
                    "image_path": drive.image_path,
                }
            }
        )
    drives.append(
        {
            "softiec": {
                "enabled": False,
                "bus_id": 11,
                "type": "DOS emulation",
                "last_error": "73,U64IEC ULTIMATE DOS V1.1,00,00",
                "partitions": [{"id": 0, "path": "/Temp/"}],
            }
        }
    )
    return ok({"drives": drives})


def _drive(state: DeviceState, call: Call) -> tuple[str, Response | None]:
    name = call.path[0] if call.path else ""
    if name not in ("a", "b", "softiec"):
        return name, error(400, f"Invalid Drive '{name}'")
    if name == "softiec":
        return name, error(405, "SubSystem does not implement command executer")
    return name, None


def _mount(state: DeviceState, call: Call, filename: str, path: str) -> Response:
    name, problem = _drive(state, call)
    if problem:
        return problem
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    kind = call.args.get("type", extension)
    mode = call.args.get("mode", "readwrite")
    if kind not in IMAGE_TYPES or mode not in MOUNT_MODES:
        return error(400, f"Invalid Type '{kind}'")
    drive = state.drives[name]
    drive.image_file, drive.image_path = filename, path
    state.record("mount", drive=name, image=f"{path}/{filename}", type=kind, mode=mode)
    return ok(
        {
            "Subsys": 1 if name == "a" else 2,
            "Ftype": IMAGE_TYPES.index(kind),
            "command": 0,
            "file": filename,
        }
    )


@route("PUT", "drives", "mount", image=True, type=False, mode=False)
def _drive_mount(state: DeviceState, call: Call) -> Response:
    image = call.args["image"]
    target = state.resolve(image)
    if target is None or not target.is_file():
        _, problem = _drive(state, call)
        return problem or error(404, "Cannot open file")
    directory, _, filename = image.rstrip("/").rpartition("/")
    return _mount(state, call, filename, directory or "/")


@route("POST", "drives", "mount", body=True, type=False, mode=False)
def _drive_mount_upload(state: DeviceState, call: Call) -> Response:
    upload = attachment_name(call)
    if upload is None:
        return error(400, "Upload of file failed.")
    (state.root / "Temp" / upload[0]).write_bytes(upload[1])
    return _mount(state, call, upload[0], "/Temp")


def _simple_drive(action: str) -> Handler:
    def run(state: DeviceState, call: Call) -> Response:
        name, problem = _drive(state, call)
        if problem:
            return problem
        drive = state.drives[name]
        if action == "remove":
            drive.image_file = drive.image_path = ""
        elif action in ("on", "off"):
            drive.enabled = action == "on"
        state.record(f"drive_{action}", drive=name)
        return ok()

    return run


for _action in ("reset", "remove", "unlink", "on", "off"):
    route("PUT", "drives", _action)(_simple_drive(_action))


@route("PUT", "drives", "set_mode", mode=True)
def _drive_set_mode(state: DeviceState, call: Call) -> Response:
    name, problem = _drive(state, call)
    if problem:
        return problem
    mode = call.args["mode"]
    if mode not in DRIVE_TYPES:
        return error(400, f"Invalid Drive Type '{mode}'")
    if state.model == "u2" and mode != "1541":
        return error(405, "This hardware only supports 1541", {"mode": mode})
    state.drives[name].mode = mode
    state.drives[name].rom_override = ""
    return ok({"mode": mode})


@route("PUT", "drives", "load_rom", file=True)
def _drive_load_rom(state: DeviceState, call: Call) -> Response:
    name, problem = _drive(state, call)
    if problem:
        return problem
    target = state.resolve(call.args["file"])
    if target is None or not target.is_file():
        return error(404, "Cannot open file")
    if target.stat().st_size not in (16384, 32768):
        return error(412, "Drive ROM is invalid")
    state.drives[name].rom_override = target.name
    return ok()


def _machine(action: str) -> Handler:
    def run(state: DeviceState, call: Call) -> Response:
        if action == "poweroff":
            if state.model not in U64_MODELS:
                return error(501, "This command is not supported on this architecture")
            state.power_off()
            return ok()
        if action == "pause":
            state.machine_state = "paused"
        elif action in ("resume", "reset", "reboot"):
            state.machine_state = "running"
        state.record(f"machine_{action}")
        if action == "reboot" and (fault := state.take_fault("reboot_downtime")):
            state.power_off()
            state.power_on_after(float(fault.params.get("seconds", 1.0)))
        return ok()

    return run


for _action in ("reset", "reboot", "pause", "resume", "poweroff", "menu_button"):
    route("PUT", "machine", _action)(_machine(_action))


def _address(call: Call) -> int | None:
    try:
        value = int(call.args["address"], 16)
    except ValueError:
        return None
    return value if 0 <= value <= 0xFFFF else None


@route("GET", "machine", "readmem", address=True, length=False, mode=False)
def _readmem(state: DeviceState, call: Call) -> Response:
    address = _address(call)
    if address is None:
        return error(400, "Invalid address")
    length = int(call.args.get("length", "256") or 0)
    if not 1 <= length <= 65536:
        return error(400, "Invalid length")
    if address + length > 0x10000:
        return error(400, "Memory read exceeds location $FFFF")
    memory = state.memory
    return Response(
        200,
        bytes(memory[address : address + length]),
        "application/octet-stream",
        {"Content-Disposition": "attachment"},
    )


def _write(state: DeviceState, address: int, data: bytes) -> Response:
    if address + len(data) > 0x10000:
        return error(400, "Memory write exceeds location $FFFF")
    state.memory[address : address + len(data)] = data
    return ok({"address": f"{address:04X}", "length": len(data)})


@route("PUT", "machine", "writemem", address=True, data=True)
def _writemem(state: DeviceState, call: Call) -> Response:
    address = _address(call)
    if address is None:
        return error(400, "Invalid address")
    try:
        data = bytes.fromhex(call.args["data"])
    except ValueError:
        return error(400, "Invalid char '?' at position 0.")
    if len(data) > 128:
        return error(
            400, "Maximum length of 128 bytes exceeded. Consider using POST method with attachment."
        )
    if not data:
        return error(400, "Use this API call to write at least one byte!")
    return _write(state, address, data)


@route("POST", "machine", "writemem", body=True, address=True)
def _writemem_upload(state: DeviceState, call: Call) -> Response:
    address = _address(call)
    upload = attachment_name(call)
    if address is None:
        return error(400, "Invalid address")
    if upload is None:
        return error(404, "Could not read data from attachment")
    return _write(state, address, upload[1])


def _runner(name: str) -> None:
    def from_device(state: DeviceState, call: Call) -> Response:
        target = state.resolve(call.args["file"])
        if target is None or not target.is_file():
            return error(404, "Cannot open file")
        state.record(name, file=call.args["file"], size=target.stat().st_size)
        state.machine_state = "running"
        return ok()

    def from_upload(state: DeviceState, call: Call) -> Response:
        upload = attachment_name(call)
        if upload is None:
            return error(400, "Upload of file failed.")
        state.record(name, file=upload[0], size=len(upload[1]), uploaded=True)
        state.machine_state = "running"
        return ok()

    extra = {"songnr": False} if name == "sidplay" else {}
    route("PUT", "runners", name, file=True, **extra)(from_device)
    route("POST", "runners", name, body=True, **extra)(from_upload)


for _name in ("run_prg", "load_prg", "run_crt", "sidplay", "modplay"):
    _runner(_name)


@route("GET", "files", "info")
def _file_info(state: DeviceState, call: Call) -> Response:
    target = state.resolve("/" + call.full_path.lstrip("/"))
    if target is None or not target.exists():
        return error(404, "FILE DOESN'T EXIST")
    return ok(
        {
            "files": {
                "path": call.full_path,
                "filename": target.name,
                "size": target.stat().st_size if target.is_file() else 0,
                "extension": target.suffix.lstrip(".").upper()[:3],
            }
        }
    )


def _create_image(kind: str, size_of: Callable[[int], int | None], **params: bool) -> None:
    def create(state: DeviceState, call: Call) -> Response:
        try:
            tracks = int(call.args.get("tracks", "35" if kind == "d64" else "0") or 0)
        except ValueError:
            tracks = 0
        size = size_of(tracks)
        if size is None:
            message = (
                "Track count should be between 35 and 41."
                if kind == "d64"
                else "Invalid number of tracks (1-255)."
            )
            return error(400, message)
        target = state.resolve("/" + call.full_path.lstrip("/"))
        if target is None or not target.parent.is_dir() or target.parent == state.root:
            return error(500, "PATH DOESN'T EXIST")
        target.write_bytes(bytes(size))
        return ok(
            {
                "bytes_written": size,
                "path": call.full_path,
                "diskname": call.args.get("diskname", target.stem),
            }
        )

    route("PUT", "files", f"create_{kind}", **params)(create)


_create_image(
    "d64",
    lambda t: 174848 + (t - 35) * 17 * 256 if 35 <= t <= 41 else None,
    tracks=False,
    diskname=False,
)
_create_image("d71", lambda t: 349696, diskname=False)
_create_image("d81", lambda t: 819200, diskname=False)
_create_image("dnp", lambda t: t * 65536 if 1 <= t <= 255 else None, tracks=True, diskname=False)
