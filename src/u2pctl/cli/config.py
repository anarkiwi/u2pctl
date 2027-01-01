"""``u2pctl config``: inspect, export, compare and apply device configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from ..backup import atomic_write, create_backup, load_backup
from ..client import UltimateClient
from ..exceptions import ApiError, ConfigurationError, ExitCode, UltimateError
from ..fleet import DeviceEntry
from ..settings import Plan, apply_plan, is_secret, make_plan, redact, validate_plan
from .common import App, get_app, planned

app = typer.Typer(help="Device configuration.", no_args_is_help=True)


class ApplyFailed(UltimateError):
    """Some settings were refused or did not read back as written."""

    exit_code = ExitCode.VERIFY_FAILED


def _coerce(value: str) -> str | int:
    return int(value) if value.lstrip("-").isdigit() else value


@app.command("list")
def list_command(ctx: typer.Context) -> None:
    """List the configuration categories."""
    state = get_app(ctx)
    state.each(
        lambda client, entry: client.config_categories(),
        lambda data: state.out.stdout.print("\n".join(data), markup=False),
    )


@app.command("get")
def get_command(
    ctx: typer.Context,
    category: Annotated[
        str | None, typer.Argument(help="Exact category name; all categories when omitted.")
    ] = None,
    item: Annotated[
        str | None, typer.Argument(help="Exact item name: shows default and accepted values.")
    ] = None,
    show_secrets: Annotated[bool, typer.Option(help="Do not hide passwords.")] = False,
) -> None:
    """Show settings. Passwords are hidden unless asked for."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> Any:
        if category and item:
            details = client.config_details(category)
            match = next((k for k in details if k.lower() == item.lower()), None)
            if match is None:
                raise ApiError(404, [f"no item {item!r} in {category!r}"], "config get")
            detail = dict(details[match])
            if is_secret(match) and not show_secrets:
                detail["current"] = "<hidden>"
            return {category: {match: detail}}
        tree = {category: client.config_category(category)} if category else client.config_all()
        return tree if show_secrets else redact(tree)[0]

    def render(data: Any) -> None:
        for name, items in data.items():
            state.out.table(name, ["Item", "Value"], [[k, v] for k, v in items.items()])

    state.each(run, render)


@app.command("set")
def set_command(ctx: typer.Context, category: str, item: str, value: str) -> None:
    """Change one setting in memory. It is lost at power-off unless 'config save' follows."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        if state.dry_run:
            return planned("set", category=category, item=item, value=value)
        client.config_set(category, item, _coerce(value))
        return {
            "set": f"{category}/{item}",
            "value": client.config_category(category).get(item),
            "persisted": False,
        }

    state.each(
        run,
        lambda d: state.out.stdout.print(str(d), markup=False),
        mutating=f"Set {category}/{item}",
    )


@app.command("export")
def export_command(
    ctx: typer.Context,
    file: Annotated[Path | None, typer.Argument(help="Output file (one device).")] = None,
    output_dir: Annotated[
        Path | None, typer.Option(help="Write DIR/<device>.json, for several devices.")
    ] = None,
    include_secrets: Annotated[bool, typer.Option(help="Keep passwords in the file.")] = False,
    force: Annotated[bool, typer.Option(help="Replace an existing file.")] = False,
) -> None:
    """Write the configuration as a versioned JSON document (stdout when no file is named)."""
    state = get_app(ctx)
    if file is not None and (state.all_devices or len(state.targets()) > 1):
        raise ConfigurationError("several devices: use --output-dir instead of a single file")

    def run(client: UltimateClient, entry: DeviceEntry) -> Any:
        backup = create_backup(client, include_secrets=include_secrets)
        path = file or (output_dir / f"{entry.name}.json" if output_dir else None)
        if path is None:
            return backup.to_json()
        if not state.dry_run:
            atomic_write(path, backup.dumps(), overwrite=force)
        return {"exported": str(path), "redacted": backup.redacted, "dry_run": state.dry_run}

    state.each(run)


def _plan_json(plan: Plan) -> dict[str, Any]:
    return {
        "changes": [
            {"setting": c.key, "current": c.current, "desired": c.desired} for c in plan.changes
        ],
        "unchanged": plan.unchanged,
        "missing_on_device": plan.missing,
        "excluded": plan.excluded,
        "only_on_device": plan.only_on_device,
        "invalid": plan.invalid,
    }


def _render_plan(state: App, data: dict[str, Any]) -> None:
    out = state.out
    if data["changes"]:
        out.table(
            "",
            ["Setting", "Device", "File"],
            [[c["setting"], c["current"], c["desired"]] for c in data["changes"]],
        )
    else:
        out.stdout.print("no differences", markup=False)
    for label, key in (
        ("not on this device", "missing_on_device"),
        ("left out (device-specific or secret)", "excluded"),
        ("invalid", "invalid"),
    ):
        if data[key]:
            out.stdout.print(f"{label}: {', '.join(data[key])}", markup=False)
    for key in ("applied", "failed", "device_errors", "saved_to_flash", "warnings"):
        if data.get(key):
            out.stdout.print(f"{key.replace('_', ' ')}: {data[key]}", markup=False)
    if "applied" in data and data.get("saved_to_flash") is None:
        out.stdout.print(
            "changes are in memory only; run 'u2pctl config save' to keep them", markup=False
        )


def apply_file(
    state: App,
    file: Path,
    categories: list[str] | None,
    include_device_specific: bool | None,
    include_secrets: bool,
    save: bool,
    *,
    restore: bool = False,
) -> None:
    """Shared by 'config import', 'config apply' and 'restore'."""
    backup = load_backup(file)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        info = client.info()
        same_device = bool(info.unique_id) and backup.device.get("unique_id") == info.unique_id
        device_specific = (
            include_device_specific
            if include_device_specific is not None
            else (restore and same_device)
        )
        plan = make_plan(
            backup.config,
            client.config_all(),
            categories=categories,
            include_device_specific=device_specific,
            include_secrets=include_secrets,
        )
        validate_plan(client, plan)
        result = {
            **_plan_json(plan),
            "warnings": backup.compatibility_warnings(info),
            "dry_run": state.dry_run,
        }
        if state.dry_run:
            return result
        if plan.invalid:
            raise ApplyFailed(f"nothing applied; invalid values: {'; '.join(plan.invalid)}")
        report = apply_plan(client, plan, save=save)
        result.update(
            applied=report.applied,
            failed=report.failed,
            device_errors=report.device_errors,
            saved_to_flash=report.saved_to_flash,
        )
        if not report.ok:
            count = f"{len(report.applied)} of {len(plan.changes)}"
            done = f"{count} settings were applied and stay applied"
            raise ApplyFailed(f"{done}; failed: {report.failed or report.device_errors}")
        return result

    state.each(
        run, lambda d: _render_plan(state, d), mutating=f"Apply {file}", confirm_single=restore
    )


@app.command("import")
def import_command(
    ctx: typer.Context,
    file: Path,
    category: Annotated[
        list[str] | None, typer.Option("--category", help="Only this category. Repeatable.")
    ] = None,
    include_device_specific: Annotated[
        bool, typer.Option(help="Also host name, unique id and network addresses.")
    ] = False,
    include_secrets: Annotated[
        bool, typer.Option(help="Also passwords found in the file.")
    ] = False,
    save: Annotated[
        bool, typer.Option("--save", help="Write to flash once every change is verified.")
    ] = False,
) -> None:
    """Apply settings from a file, then read each one back. Not transactional: see --dry-run."""
    apply_file(get_app(ctx), file, category, include_device_specific, include_secrets, save)


app.command(
    "apply",
    help="Deploy a shared settings file; device-specific settings are left alone unless asked for.",
)(import_command)


@app.command("diff")
def diff_command(
    ctx: typer.Context,
    file: Path,
    exit_code: Annotated[
        bool, typer.Option("--exit-code", help="Exit 10 when there are differences.")
    ] = False,
    include_device_specific: Annotated[
        bool, typer.Option(help="Also compare host name and network addresses.")
    ] = False,
) -> None:
    """Compare a device with a settings file."""
    state = get_app(ctx)
    backup = load_backup(file)
    found: list[bool] = []

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        plan = make_plan(
            backup.config, client.config_all(), include_device_specific=include_device_specific
        )
        found.append(bool(plan.changes or plan.missing))
        return _plan_json(plan)

    state.each(run, lambda d: _render_plan(state, d))
    if exit_code and any(found):
        raise typer.Exit(ExitCode.DIFFERENCES)


def _simple(name: str, action: str, doc: str, *, destructive: bool = False) -> None:
    def command(ctx: typer.Context) -> None:
        state = get_app(ctx)

        def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
            if state.dry_run:
                return planned(action)
            if action == "save_to_flash":
                return {"written": client.config_save_to_flash()}
            getattr(client, f"config_{action}")()
            return {"done": action}

        state.each(
            run,
            lambda d: state.out.stdout.print(str(d), markup=False),
            mutating=doc.split(".")[0],
            confirm_single=destructive,
        )

    command.__doc__ = doc
    app.command(name)(command)


_simple("save", "save_to_flash", "Write the settings in memory to flash so they survive power-off.")
_simple(
    "reload",
    "load_from_flash",
    "Discard unsaved changes and reload the settings from flash.",
    destructive=True,
)
_simple(
    "reset",
    "reset_to_default",
    "Reset the settings in memory to factory defaults (flash is not touched).",
    destructive=True,
)
