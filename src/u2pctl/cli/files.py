"""``u2pctl files``: the device's storage, over FTP."""

from __future__ import annotations

import posixpath
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

import typer

from ..client import UltimateClient
from ..exceptions import ConfigurationError
from ..fleet import DeviceEntry
from ..models import to_jsonable
from ..sync import apply_plan, load_manifest, make_plan, manifest_path, scan_local, scan_remote
from .common import get_app, planned

app = typer.Typer(help="Files on the device's storage (FTP).", no_args_is_help=True)

Force = Annotated[bool, typer.Option("--force", help="Replace existing files.")]
Verify = Annotated[bool, typer.Option("--verify", help="Read uploads back and compare SHA-256.")]


@app.command("ls")
def ls_command(ctx: typer.Context, path: Annotated[str, typer.Argument()] = "/") -> None:
    """List a directory, for example /Usb0/."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> Any:
        with client.ftp() as ftp:
            return to_jsonable(ftp.listdir(path))

    state.each(
        run,
        lambda data: state.out.table(
            "",
            ["Name", "Size", "Modified"],
            [
                [
                    e["name"] + ("/" if e["is_dir"] else ""),
                    "" if e["is_dir"] else e["size"],
                    e["modified"],
                ]
                for e in data
            ],
        ),
    )


def _download(
    ctx: typer.Context, remote: str, local: Path | None, recursive: bool, force: bool
) -> None:
    state = get_app(ctx)
    several = state.all_devices or len(state.targets()) > 1

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        base = local or Path(posixpath.basename(remote.rstrip("/")) or "download")
        if several:
            base = Path(entry.name) / base if local is None else local / entry.name
        if state.dry_run:
            return planned("download", remote=remote, local=str(base))
        with client.ftp() as ftp:
            if recursive:
                with state.out.progress(f"{entry.name} {remote}", None) as tick:
                    written = ftp.download_tree(remote, base, overwrite=force, progress=tick)
                return {"downloaded": [str(p) for p in written], "local": str(base)}
            target = base / posixpath.basename(remote) if base.is_dir() else base
            with state.out.progress(f"{entry.name} {remote}", ftp.size(remote)) as tick:
                digest = ftp.download(remote, target, overwrite=force, progress=tick)
            return {"downloaded": [str(target)], "sha256": digest}

    state.each(run, state.out.fields)


@app.command("get")
def get_command(
    ctx: typer.Context,
    remote: str,
    local: Annotated[Path | None, typer.Argument()] = None,
    force: Force = False,
) -> None:
    """Download one file. The size is checked against what the device reports."""
    _download(ctx, remote, local, False, force)


@app.command("download")
def download_command(
    ctx: typer.Context,
    remote: str,
    local: Annotated[Path | None, typer.Argument()] = None,
    recursive: Annotated[bool, typer.Option("--recursive", "-r")] = False,
    force: Force = False,
) -> None:
    """Download a file, or with --recursive a directory tree."""
    _download(ctx, remote, local, recursive, force)


def _upload(
    ctx: typer.Context, local: Path, remote: str, recursive: bool, force: bool, verify: bool
) -> None:
    state = get_app(ctx)
    if not local.exists():
        raise ConfigurationError(f"{local}: no such file or directory")
    if local.is_dir() and not recursive:
        raise ConfigurationError(f"{local} is a directory; use 'files upload --recursive'")

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        if state.dry_run:
            return planned("upload", local=str(local), remote=remote)
        with client.ftp() as ftp:
            if local.is_dir():
                total = sum(p.stat().st_size for p in local.rglob("*") if p.is_file())
                with state.out.progress(f"{entry.name} {remote}", total) as tick:
                    stored = ftp.upload_tree(
                        local, remote, overwrite=force, verify=verify, progress=tick
                    )
                return {"uploaded": stored, "verified": verify}
            target = (
                posixpath.join(remote, local.name)
                if remote.endswith("/") or ftp.is_dir(remote)
                else remote
            )
            with state.out.progress(f"{entry.name} {target}", local.stat().st_size) as tick:
                digest = ftp.upload(local, target, overwrite=force, verify=verify, progress=tick)
            return {"uploaded": [target], "sha256": digest, "verified": verify}

    state.each(run, state.out.fields, mutating=f"Upload {local}")


@app.command("put")
def put_command(
    ctx: typer.Context, local: Path, remote: str, force: Force = False, verify: Verify = False
) -> None:
    """Upload one file. A remote path ending in '/' keeps the local name."""
    _upload(ctx, local, remote, False, force, verify)


@app.command("upload")
def upload_command(
    ctx: typer.Context,
    local: Path,
    remote: str,
    recursive: Annotated[bool, typer.Option("--recursive", "-r")] = False,
    force: Force = False,
    verify: Verify = False,
) -> None:
    """Upload a file, or with --recursive a directory tree."""
    _upload(ctx, local, remote, recursive, force, verify)


@app.command("mkdir")
def mkdir_command(
    ctx: typer.Context,
    path: str,
    parents: Annotated[
        bool, typer.Option("--parents/--no-parents", help="Create missing parent directories.")
    ] = True,
) -> None:
    """Create a directory."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        if state.dry_run:
            return planned("mkdir", path=path)
        with client.ftp() as ftp:
            ftp.mkdir(path, parents=parents)
        return {"created": path}

    state.each(run, state.out.fields, mutating=f"Create {path}")


@app.command("rm")
def rm_command(
    ctx: typer.Context,
    path: str,
    directory: Annotated[bool, typer.Option("--dir", help="Remove an empty directory.")] = False,
) -> None:
    """Delete a file, or with --dir an empty directory."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        if state.dry_run:
            return planned("remove", path=path)
        with client.ftp() as ftp:
            if directory:
                ftp.rmdir(path)
            else:
                ftp.remove(path)
        return {"removed": path}

    state.each(
        run,
        state.out.fields,
        mutating=f"Delete {path}",
        confirm_single=True,
    )


@app.command("mv")
def mv_command(ctx: typer.Context, source: str, destination: str) -> None:
    """Rename or move a file or directory."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        if state.dry_run:
            return planned("rename", source=source, destination=destination)
        with client.ftp() as ftp:
            ftp.rename(source, destination)
        return {"renamed": source, "to": destination}

    state.each(run, state.out.fields, mutating=f"Rename {source}")


@app.command("sync")
def sync_command(
    ctx: typer.Context,
    local: Path,
    remote: str,
    pull: Annotated[
        bool, typer.Option("--pull", help="Mirror the device to the local directory instead.")
    ] = False,
    delete: Annotated[
        bool, typer.Option("--delete", help="Remove files the source side does not have.")
    ] = False,
    verify: Verify = False,
    trust_size: Annotated[
        bool,
        typer.Option(
            "--trust-size",
            help="Record files present on both sides with equal size as identical, unread.",
        ),
    ] = False,
) -> None:
    """Mirror a local directory to the device (or back with --pull), moving only changes.

    A local manifest remembers what was transferred, so unchanged files cost one
    directory listing instead of a transfer. Use --dry-run to see the plan.
    """
    state = get_app(ctx)
    several = state.all_devices or len(state.targets()) > 1
    if not pull and not local.is_dir():
        raise ConfigurationError(f"{local}: not a directory")

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        root = local / entry.name if pull and several else local
        record = manifest_path(entry.unique_id or entry.host, root, remote)
        with client.ftp() as ftp:
            here = scan_local(root)
            expected = len({parent for name in here for parent in PurePosixPath(name).parents})
            with state.out.counter(
                f"{entry.name} scan {remote}", expected or None, "dirs"
            ) as meter:
                there = scan_remote(ftp, remote, meter.step)
            plan = make_plan(here, there, load_manifest(record), push=not pull, delete=delete)
            result: dict[str, Any] = {
                "direction": "pull" if pull else "push",
                "transfer": plan.transfer,
                "transfer_bytes": plan.transfer_bytes,
                "unchanged": len(plan.unchanged),
                "delete": plan.delete,
                "only_on_destination": plan.extra,
                "dry_run": state.dry_run,
            }
            if state.dry_run:
                return result
            with state.out.counter(
                f"{entry.name} {remote}", len(plan.transfer), "files", plan.transfer_bytes
            ) as meter:
                report = apply_plan(
                    ftp,
                    plan,
                    root,
                    remote,
                    record,
                    remote=there,
                    verify=verify,
                    trust_size=trust_size,
                    progress=meter.add_bytes,
                    file_done=meter.step,
                )
        result.update(
            transferred=report.transferred,
            already_identical=report.adopted,
            deleted=report.deleted,
        )
        return result

    state.each(run, state.out.fields, mutating=f"Sync {local} with {remote}", confirm_single=delete)
