"""``u2pctl simulate`` and ``u2pctl simctl``: run and steer simulated devices."""

from __future__ import annotations

import json
import signal
import sys
import threading
from pathlib import Path
from typing import Annotated, Any

import tomli_w
import typer

from ..backup import atomic_write
from ..exceptions import ConfigurationError
from ..simulator import DEMO_FLEET, FAULTS, DeviceSpec, SimControl, SimulatedDevice, build_image
from ..simulator.images import EXTENSIONS, FAMILIES
from ..simulator.releases import ReleaseServer
from .common import get_app

DEMO_RELEASES = "3.14d,3.16"

control_app = typer.Typer(
    help="Steer a running simulator. None of this exists on real hardware.", no_args_is_help=True
)


def simulate(
    model: Annotated[str, typer.Option(help="u2, u2p, u2pl, u64, u64e or u64e2.")] = "u2p",
    firmware: Annotated[str, typer.Option(help="Firmware version to report.")] = "3.14d",
    name: Annotated[str, typer.Option(help="Alias used in --write-config.")] = "sim",
    unique_id: str = "A1B2C3",
    password: Annotated[str, typer.Option(help="Network password of the simulated device.")] = "",
    http_port: Annotated[int, typer.Option(help="0 picks a free port.")] = 0,
    ftp_port: int = 0,
    discovery_port: int = 0,
    tcp_port: int = 0,
    control_port: int = 0,
    bind: Annotated[str, typer.Option(help="Address to listen on.")] = "127.0.0.1",
    fleet: Annotated[
        str, typer.Option(help="'demo' starts three devices with drifted settings instead of one.")
    ] = "",
    root: Annotated[
        Path | None, typer.Option(help="Directory for the simulated storage [default: temporary].")
    ] = None,
    releases: Annotated[
        str,
        typer.Option(
            help="Also serve a synthetic release list with these versions, comma separated."
        ),
    ] = "",
    write_config: Annotated[
        Path | None,
        typer.Option(help="Write a u2pctl configuration file for the simulated devices."),
    ] = None,
) -> None:
    """Run simulated Ultimate devices on local, unprivileged ports until interrupted."""
    if fleet not in ("", "demo"):
        raise ConfigurationError("the only built-in fleet is 'demo'")
    specs = (
        list(DEMO_FLEET)
        if fleet
        else [
            DeviceSpec(
                name=name,
                model=model,
                firmware=firmware,
                unique_id=unique_id,
                password=password,
                http_port=http_port,
                ftp_port=ftp_port,
                discovery_port=discovery_port,
                tcp_port=tcp_port,
                control_port=control_port,
            )
        ]
    )
    devices = [
        SimulatedDevice(spec, host=bind, root=root / spec.name if root else None).start()
        for spec in specs
    ]
    if fleet:
        devices[1].state.current["Drive A Settings"]["Drive Bus ID"] = 10
        devices[2].state.current["Drive B Settings"]["Drive"] = "Enabled"
        for device in devices[1:]:
            device.state.flash = json.loads(json.dumps(device.state.current))
    entries = {device.spec.name: device.fleet_entry() for device in devices}
    if write_config is not None:
        atomic_write(
            write_config,
            tomli_w.dumps({"defaults": {"timeout": 5, "concurrency": 3}, "devices": entries}),
        )
    ready: dict[str, Any] = {"ready": True, "devices": entries}
    mirror = None
    if releases or fleet:
        mirror = ReleaseServer((releases or DEMO_RELEASES).split(","), host=bind)
        mirror.start()
        ready["releases_url"] = mirror.url
    sys.stdout.write(json.dumps(ready) + "\n")
    sys.stdout.flush()
    stop = threading.Event()
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: stop.set())
    stop.wait()
    for device in devices:
        device.stop()
    if mirror is not None:
        mirror.stop()


def _control(ctx: typer.Context, control_port: int | None) -> SimControl:
    if control_port:
        return SimControl(control_port)
    entry = get_app(ctx).targets()[0]
    if not entry.control_port:
        raise ConfigurationError(f"device {entry.name} has no control_port: it is not a simulator")
    return SimControl(entry.control_port, entry.host)


Port = Annotated[
    int | None, typer.Option("--control-port", help="Control port; default: the selected device's.")
]


@control_app.command("state")
def state_command(ctx: typer.Context, control_port: Port = None) -> None:
    """Dump the simulator's internal state."""
    get_app(ctx).out.emit(_control(ctx, control_port).state())


@control_app.command("faults")
def faults_command(ctx: typer.Context) -> None:
    """List the failure scenarios that can be injected."""
    state = get_app(ctx)
    state.out.emit(
        FAULTS, lambda data: state.out.table("", ["Fault", "Effect"], list(data.items()))
    )


@control_app.command("fault")
def fault_command(
    ctx: typer.Context,
    name: str,
    match: Annotated[
        str, typer.Option(help="Only operations containing this text, e.g. 'PUT machine:reset'.")
    ] = "",
    count: Annotated[
        int | None, typer.Option(help="Number of times it triggers [default: until cleared].")
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", help="KEY=JSON-VALUE. Repeatable.")
    ] = None,
    control_port: Port = None,
) -> None:
    """Inject a failure scenario."""
    params: dict[str, Any] = {}
    for pair in param or []:
        key, _, value = pair.partition("=")
        try:
            params[key] = json.loads(value)
        except ValueError:
            params[key] = value
    try:
        _control(ctx, control_port).fault(name, match=match, count=count, **params)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
    get_app(ctx).out.emit({"fault": name, "match": match, "count": count, "params": params})


@control_app.command("clear-faults")
def clear_command(ctx: typer.Context, control_port: Port = None) -> None:
    """Remove every injected failure."""
    _control(ctx, control_port).clear_faults()
    get_app(ctx).out.emit({"faults": []})


@control_app.command("power")
def power_command(
    ctx: typer.Context,
    state: Annotated[str, typer.Argument(help="on, off or cycle.")],
    control_port: Port = None,
) -> None:
    """Switch the simulated device off or on. Unsaved settings are lost, as on hardware."""
    try:
        _control(ctx, control_port).power(state)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
    get_app(ctx).out.emit({"power": state})


@control_app.command("complete-update")
def complete_update_command(
    ctx: typer.Context,
    path: Annotated[str, typer.Argument(help="The staged update file on the device.")],
    decline: Annotated[
        bool, typer.Option("--decline", help="Answer NO to 'Flash Runtime?'.")
    ] = False,
    control_port: Port = None,
) -> None:
    """Stand in for the person at the C64: run the update file, confirm, power-cycle."""
    try:
        snapshot = _control(ctx, control_port).complete_update(path, flash=not decline)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
    get_app(ctx).out.emit({"firmware": snapshot["firmware"], "flashed": not decline})


@control_app.command("make-image")
def make_image_command(
    ctx: typer.Context,
    version: str,
    output: Path,
    model: Annotated[str, typer.Option(help="Model the synthetic image is for.")] = "u2p",
    multi_target: Annotated[
        bool,
        typer.Option(
            "--multi-target", help="Write a .cfw style image with a product family header."
        ),
    ] = False,
) -> None:
    """Write a synthetic update image (not firmware) that the simulator accepts."""
    if model not in EXTENSIONS:
        raise ConfigurationError(f"unknown model {model!r}")
    data = build_image(version, family=FAMILIES[model] if multi_target else None)
    atomic_write(output, data)
    get_app(ctx).out.emit({"written": str(output), "bytes": len(data), "synthetic": True})


def main() -> None:
    """``u2pctl-sim``: the simulator on its own."""
    typer.run(simulate)
