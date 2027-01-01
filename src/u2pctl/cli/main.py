"""Entry point, global options and the top-level commands."""

from __future__ import annotations

import json
import logging
import socket
import sys
from pathlib import Path
from typing import Annotated, Any

import click
import typer

from .. import __version__
from ..backup import atomic_write, create_backup
from ..client import UltimateClient
from ..discovery import NO_REPLY_HINTS, Target, discover
from ..exceptions import ConfigurationError, ExitCode, UltimateError
from ..fleet import DeviceEntry
from ..inventory import gather
from ..models import to_jsonable
from ..output import Output
from . import config as config_commands
from . import drives, files, firmware, machine, simulate
from .common import App, get_app, hoist_global_options, planned

app = typer.Typer(
    name="u2pctl",
    help="Manage 1541 Ultimate-II+ cartridges (and related Ultimate devices) over Ethernet.\n\n"
    "Global options may be given before or after the subcommand.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
devices_app = typer.Typer(help="Saved devices in the configuration file.", no_args_is_help=True)
app.add_typer(devices_app, name="devices")
app.add_typer(config_commands.app, name="config")
app.add_typer(files.app, name="files")
app.add_typer(drives.app, name="drives")
app.add_typer(machine.app, name="machine")
app.add_typer(firmware.app, name="firmware")
app.add_typer(simulate.control_app, name="simctl")
app.command("simulate")(simulate.simulate)


def _version(value: bool) -> None:
    if value:
        typer.echo(f"u2pctl {__version__}")
        raise typer.Exit


@app.callback()
def main_options(
    ctx: typer.Context,
    host: Annotated[
        list[str] | None, typer.Option("--host", help="Device address or host name. Repeatable.")
    ] = None,
    device: Annotated[
        list[str] | None,
        typer.Option("--device", help="Saved device alias or unique id. Repeatable."),
    ] = None,
    all_devices: Annotated[bool, typer.Option("--all", help="Every saved device.")] = False,
    config: Annotated[
        Path | None, typer.Option("--config", help="Configuration file [env: U2PCTL_CONFIG].")
    ] = None,
    timeout: Annotated[
        float | None, typer.Option("--timeout", help="Seconds to wait for a device.")
    ] = None,
    json_mode: Annotated[
        bool, typer.Option("--json", help="Machine-readable JSON on stdout.")
    ] = False,
    quiet: Annotated[bool, typer.Option("--quiet", help="No informational messages.")] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Protocol diagnostics on stderr.")
    ] = False,
    no_color: Annotated[bool, typer.Option("--no-color", help="Plain text output.")] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what would change; change nothing.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask for confirmation.")] = False,
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show the version.")
    ] = False,
) -> None:
    if verbose:
        logging.basicConfig(level=logging.DEBUG, stream=sys.stderr, format="%(name)s: %(message)s")
    ctx.obj = App(
        out=Output(json_mode=json_mode, quiet=quiet, verbose=verbose, no_color=no_color),
        config_path=config,
        hosts=host or [],
        devices=device or [],
        all_devices=all_devices,
        timeout=timeout,
        dry_run=dry_run,
        yes=yes,
    )


@app.command("discover")
def discover_command(
    ctx: typer.Context,
    target: Annotated[
        list[str] | None,
        typer.Option("--target", help="Ask HOST[:PORT] directly instead of broadcasting."),
    ] = None,
    interface: Annotated[
        list[str] | None, typer.Option("--interface", help="Local IPv4 address to broadcast from.")
    ] = None,
    port: Annotated[int, typer.Option("--port", help="UDP port of the ident service.")] = 64,
    saved: Annotated[
        bool, typer.Option("--saved", help="Ask every saved device directly.")
    ] = False,
) -> None:
    """Find Ultimate devices with the UDP ident service (firmware 3.11 and later)."""
    state = get_app(ctx)
    targets = [Target.parse(t, port) for t in target or []]
    known = {(d.host, d.discovery_port): d.name for d in state.fleet.devices.values()}
    if saved or (not targets and any(d.discovery_port != 64 for d in state.fleet.devices.values())):
        targets += [Target(host, udp) for host, udp in known]
    result = discover(
        targets or None, timeout=state.timeout or 2.0, interfaces=interface, port=port
    )
    rows = [
        {**to_jsonable(d), "model": d.model.value, "saved_as": known.get((d.address, d.port), "")}
        for d in result.devices
    ]
    for problem in result.malformed + result.send_errors:
        state.out.warn(problem)
    if not rows:
        state.out.info("No device answered. Possible reasons:")
        for hint in NO_REPLY_HINTS:
            state.out.info(f"  - {hint}")

    def render(data: Any) -> None:
        state.out.table(
            "",
            ["Address", "Host name", "Product", "Firmware", "Unique id", "Password", "Saved as"],
            [
                [
                    r["address"],
                    r["hostname"],
                    r["product"],
                    r["firmware_version"],
                    r["unique_id"],
                    "yes" if r["password_protected"] else "no",
                    r["saved_as"],
                ]
                for r in data
            ],
        )

    state.out.emit(rows, render)


@devices_app.command("list")
def devices_list(ctx: typer.Context) -> None:
    """List saved devices. Passwords are never shown."""
    state = get_app(ctx)
    rows = [
        {
            "name": d.name,
            "host": d.host,
            "unique_id": d.unique_id,
            "password": (
                "env:" + d.password_env if d.password_env else ("set" if d.password else "")
            ),
            "http_port": d.http_port,
            "ftp_port": d.ftp_port,
        }
        for d in (state.fleet.devices[n] for n in sorted(state.fleet.devices))
    ]
    state.out.emit(
        rows,
        lambda data: state.out.table(
            str(state.fleet.path),
            ["Name", "Host", "Unique id", "Password", "HTTP", "FTP"],
            [
                [r["name"], r["host"], r["unique_id"], r["password"], r["http_port"], r["ftp_port"]]
                for r in data
            ],
        ),
    )


@devices_app.command("add")
def devices_add(
    ctx: typer.Context,
    name: str,
    host: str,
    password_env: Annotated[
        str, typer.Option(help="Environment variable that holds the network password.")
    ] = "",
    unique_id: Annotated[
        str, typer.Option(help="The device's unique id, as 'discover' shows it.")
    ] = "",
    http_port: int = 80,
    ftp_port: int = 21,
    tcp_port: int = 64,
    discovery_port: int = 64,
) -> None:
    """Save a device under an alias."""
    state = get_app(ctx)
    entry = DeviceEntry(
        name=name,
        host=host,
        password_env=password_env,
        unique_id=unique_id,
        http_port=http_port,
        ftp_port=ftp_port,
        tcp_port=tcp_port,
        discovery_port=discovery_port,
    )
    if not state.dry_run:
        state.fleet.devices[name] = entry
        state.fleet.save()
    state.out.emit(
        {"saved": name, "host": host, "config": str(state.fleet.path), "dry_run": state.dry_run},
        lambda d: state.out.info(f"saved {name} ({host}) in {state.fleet.path}"),
    )


@devices_app.command("remove")
def devices_remove(ctx: typer.Context, name: str) -> None:
    """Forget a saved device."""
    state = get_app(ctx)
    if name not in state.fleet.devices:
        raise ConfigurationError(f"no saved device {name!r}")
    if not state.dry_run:
        del state.fleet.devices[name]
        state.fleet.save()
    state.out.emit(
        {"removed": name, "dry_run": state.dry_run}, lambda d: state.out.info(f"removed {name}")
    )


@app.command("info")
def info_command(ctx: typer.Context) -> None:
    """Product, firmware version and identity of a device."""
    state = get_app(ctx)
    state.each(
        lambda client, entry: {
            **to_jsonable(client.info()),
            "model": client.info(cached=True).model.value,
        },
        lambda data: state.out.table(
            "", ["Field", "Value"], [[k, v] for k, v in data.items() if v != ""]
        ),
    )


@app.command("inventory")
def inventory_command(ctx: typer.Context) -> None:
    """Hardware, firmware, capabilities and drives. Never contains passwords."""
    state = get_app(ctx)

    def render(data: Any) -> None:
        drives_text = ", ".join(
            f"{d['name']}:{d['type']}#{d['bus_id']}{'' if d['enabled'] else ' (off)'}"
            for d in data["drives"]
        )
        state.out.table(
            "",
            ["Field", "Value"],
            [
                ["host", data["host"]],
                ["product", data["product"]],
                ["firmware", data["firmware_version"]],
                ["hostname", data["hostname"]],
                ["unique id", data["unique_id"]],
                ["REST API", data["api_version"]],
                ["drives", drives_text],
            ],
        )

    state.each(lambda client, entry: gather(client), render)


def _probe(host: str, port: int, timeout: float) -> str:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return "open"
    except TimeoutError:
        return "no answer"
    except OSError as exc:
        return f"closed ({exc.strerror or exc})"


@app.command("doctor")
def doctor_command(ctx: typer.Context) -> None:
    """Check what a device answers on each service and explain what is wrong."""
    state = get_app(ctx)

    def check(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        timeout = state.timeout_seconds
        report: dict[str, Any] = {
            "host": entry.host,
            "services": {
                "http": _probe(entry.host, entry.http_port, timeout),
                "ftp": _probe(entry.host, entry.ftp_port, timeout),
                "command_socket": _probe(entry.host, entry.tcp_port, timeout),
            },
            "advice": [],
        }
        found = discover(
            [Target(entry.host, entry.discovery_port)], timeout=min(timeout, 2.0)
        ).devices
        report["services"]["ident"] = "answers" if found else "no answer"
        if found and found[0].password_protected and not entry.resolve_password():
            report["advice"].append("the device has a network password; set password_env for it")
        try:
            info = client.info()
            report["rest"] = f"ok: {info.product} {info.firmware_version}"
        except UltimateError as exc:
            report["rest"] = f"{type(exc).__name__}: {exc}"
            if report["services"]["http"] != "open":
                report["advice"].append(
                    "no web service: firmware before 3.11 has none, and from 3.12 the "
                    "'Web Remote Control Service' can be disabled in Network Settings"
                )
        if not found:
            report["advice"].append(
                "no ident reply: 'Ultimate Ident Service' may be disabled, "
                "or the firmware predates 3.11"
            )
        return report

    def render(data: Any) -> None:
        state.out.table(
            data["host"], ["Check", "Result"], [*data["services"].items(), ("rest", data["rest"])]
        )
        for line in data["advice"]:
            state.out.stdout.print(f"- {line}", markup=False)

    state.each(check, render)


@app.command("backup")
def backup_command(
    ctx: typer.Context,
    output_dir: Annotated[
        Path, typer.Option(help="Backups go to DIR/<device>/backup.json.")
    ] = Path("backups"),
    include_secrets: Annotated[bool, typer.Option(help="Keep passwords in the file.")] = False,
    force: Annotated[bool, typer.Option(help="Replace an existing backup.")] = False,
) -> None:
    """Save a configuration backup (settings only: no files, no firmware)."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        path = output_dir / entry.name / "backup.json"
        backup = create_backup(client, include_secrets=include_secrets)
        if not state.dry_run:
            atomic_write(path, backup.dumps(), overwrite=force)
        return {
            "backup": str(path),
            "categories": len(backup.config),
            "redacted": backup.redacted,
            "dry_run": state.dry_run,
        }

    state.each(
        run,
        lambda d: state.out.stdout.print(
            f"{'would write' if d['dry_run'] else 'wrote'} {d['backup']} "
            f"({d['categories']} categories, {len(d['redacted'])} secrets left out)",
            markup=False,
        ),
    )


@app.command("restore")
def restore_command(
    ctx: typer.Context,
    file: Path,
    category: Annotated[
        list[str] | None, typer.Option("--category", help="Restore only this category. Repeatable.")
    ] = None,
    include_device_specific: Annotated[
        bool | None,
        typer.Option(
            "--include-device-specific/--no-device-specific",
            help="Host name, unique id and addresses. "
            "Default: only onto the device the backup came from.",
        ),
    ] = None,
    include_secrets: Annotated[
        bool, typer.Option(help="Also write passwords found in the file.")
    ] = False,
    save: Annotated[
        bool, typer.Option("--save", help="Write the result to flash once verified.")
    ] = False,
) -> None:
    """Apply a configuration backup to a device and verify it by reading back."""
    config_commands.apply_file(
        get_app(ctx), file, category, include_device_specific, include_secrets, save, restore=True
    )


@app.command("run")
def run_command(
    ctx: typer.Context,
    file: str,
    remote: Annotated[bool, typer.Option("--remote", help="FILE is a path on the device.")] = False,
    load_only: Annotated[
        bool, typer.Option("--load-only", help="Load a .prg without starting it.")
    ] = False,
    song: Annotated[int | None, typer.Option(help="Subtune of a .sid file.")] = None,
) -> None:
    """Run a .prg, .crt, .sid or .mod file.

    A local file is sent along; a path on the device is used in place.
    """
    state = get_app(ctx)
    local = Path(file)
    use_remote = remote or not local.is_file()
    if use_remote and not file.startswith("/"):
        raise ConfigurationError(f"{file}: no such local file (device paths start with '/')")

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        if state.dry_run:
            return planned("run", file=file, source="device" if use_remote else "upload")
        runner = (
            client.run(file, load_only=load_only, song=song)
            if use_remote
            else client.run_upload(local, load_only=load_only, song=song)
        )
        return {"ran": file, "runner": runner, "source": "device" if use_remote else "upload"}

    state.each(
        run, lambda d: state.out.stdout.print(json.dumps(d), markup=False), mutating=f"Run {file}"
    )


def main() -> None:
    """Console entry point: maps every failure to a documented exit code."""
    argv = hoist_global_options(sys.argv[1:])
    command = typer.main.get_command(app)
    try:
        result = command.main(args=argv, prog_name="u2pctl", standalone_mode=False)
    except click.exceptions.Abort:
        sys.exit(ExitCode.ERROR)
    except click.ClickException as exc:
        exc.show()
        sys.exit(ExitCode.USAGE)
    except UltimateError as exc:
        if "--json" in argv:
            sys.stdout.write(
                json.dumps(
                    {
                        "error": {
                            "type": type(exc).__name__,
                            "message": str(exc),
                            "exit_code": int(exc.exit_code),
                        }
                    }
                )
                + "\n"
            )
        sys.stderr.write(f"error: {exc}\n")
        sys.exit(int(exc.exit_code))
    sys.exit(result if isinstance(result, int) else 0)
