"""``u2pctl drives``: the emulated disk drives."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from ..client import UltimateClient
from ..fleet import DeviceEntry
from ..models import to_jsonable
from .common import get_app, planned

app = typer.Typer(help="Emulated drives A and B, and the software IEC drive.", no_args_is_help=True)


@app.command("list")
def list_command(ctx: typer.Context) -> None:
    """Show each drive, its bus id and the mounted image."""
    state = get_app(ctx)
    state.each(
        lambda client, entry: to_jsonable(client.drives()),
        lambda data: state.out.table(
            "",
            ["Drive", "On", "Bus id", "Type", "ROM", "Image"],
            [
                [
                    d["name"],
                    "yes" if d["enabled"] else "no",
                    d["bus_id"],
                    d["type"],
                    d["rom"],
                    f"{d['image_path']}/{d['image_file']}" if d["image_file"] else "",
                ]
                for d in data
            ],
        ),
    )


def _act(ctx: typer.Context, description: str, action: Any, **detail: Any) -> None:
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        if state.dry_run:
            return planned(description, **detail)
        action(client)
        return {"done": description, **detail}

    state.each(run, lambda d: state.out.stdout.print(str(d), markup=False), mutating=description)


@app.command("mount")
def mount_command(
    ctx: typer.Context,
    drive: str,
    image: str,
    image_type: Annotated[
        str | None,
        typer.Option("--type", help="d64, g64, d71, g71 or d81; default: the file extension."),
    ] = None,
    mode: Annotated[str | None, typer.Option(help="readwrite, readonly or unlinked.")] = None,
    upload: Annotated[
        bool, typer.Option("--upload", help="IMAGE is a local file to send along.")
    ] = False,
) -> None:
    """Mount a disk image that is on the device, or with --upload a local one."""
    if upload:
        _act(
            ctx,
            "mount",
            lambda c: c.drive_mount_upload(drive, Path(image), image_type=image_type, mode=mode),
            drive=drive,
            image=image,
            uploaded=True,
        )
    else:
        _act(
            ctx,
            "mount",
            lambda c: c.drive_mount(drive, image, image_type=image_type, mode=mode),
            drive=drive,
            image=image,
        )


def _drive_command(name: str, command: str, doc: str) -> None:
    def run(ctx: typer.Context, drive: str) -> None:
        _act(ctx, name, lambda c: c.drive_command(drive, command), drive=drive)

    run.__doc__ = doc
    app.command(name)(run)


_drive_command("eject", "remove", "Remove the mounted disk.")
_drive_command(
    "unlink", "unlink", "Keep the disk mounted but stop writing changes to its image file."
)
_drive_command("reset", "reset", "Reset the drive; the disk stays mounted.")
_drive_command("on", "on", "Turn the drive on.")
_drive_command("off", "off", "Turn the drive off, freeing its bus id.")


@app.command("mode")
def mode_command(ctx: typer.Context, drive: str, mode: str) -> None:
    """Switch the emulated model: 1541, 1571 or 1581 (the Ultimate II only has 1541)."""
    _act(ctx, "set mode", lambda c: c.drive_set_mode(drive, mode), drive=drive, mode=mode)
