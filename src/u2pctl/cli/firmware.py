"""``u2pctl firmware``: releases, images, staging and upgrade tracking."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from ..backup import atomic_write, create_backup, load_backup
from ..client import UltimateClient
from ..exceptions import ExitCode, IncompatibleFirmwareError, VerificationError
from ..firmware import (
    MANUAL_STEPS,
    FirmwareStore,
    Status,
    UpgradeState,
    check_compatibility,
    check_device,
    inspect_image,
    resolve_stage_dir,
    stage_image,
    state_dir,
    verify_installed,
    wait_for_version,
)
from ..fleet import DeviceEntry, DeviceSkipped
from ..models import Model, to_jsonable
from ..settings import make_plan
from ..versions import FirmwareVersion
from .common import App, get_app, planned

app = typer.Typer(
    help="Firmware versions, official releases and staging.\n\n"
    "u2pctl never flashes firmware: the update is started and confirmed at the device.",
    no_args_is_help=True,
)

Offline = Annotated[
    bool, typer.Option("--offline", help="Use only what is already in the local cache.")
]
StageDir = Annotated[
    str | None,
    typer.Option(
        "--stage-dir",
        help="Directory on the device [default: firmware/ on its only USB or SD storage].",
    ),
]


def _print(state: App) -> Any:
    return state.out.fields


@app.command("current")
def current_command(ctx: typer.Context) -> None:
    """Show the installed firmware version."""
    state = get_app(ctx)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        info = client.info()
        return {
            "product": info.product,
            "model": info.model.value,
            "firmware_version": info.firmware_version,
            "fpga_version": info.fpga_version,
            "core_version": info.core_version,
        }

    state.each(
        run,
        lambda d: state.out.stdout.print(
            f"{d['product']} firmware {d['firmware_version']}", markup=False
        ),
    )


@app.command("releases")
def releases_command(ctx: typer.Context, offline: Offline = False) -> None:
    """List the official release archives (from the upstream ultimate_releases repository)."""
    state = get_app(ctx)
    releases = FirmwareStore().releases(offline=offline)
    state.out.emit(
        releases,
        lambda data: state.out.table(
            "",
            ["Version", "Archive", "Size", "Models"],
            [[r.version, r.archive, r.size, " ".join(r.models)] for r in data],
        ),
    )


@app.command("check")
def check_command(
    ctx: typer.Context,
    offline: Offline = False,
    exit_code: Annotated[
        bool, typer.Option("--exit-code", help="Exit 10 when an update is available.")
    ] = False,
) -> None:
    """Compare the installed version with the newest official release."""
    state = get_app(ctx)
    releases = FirmwareStore().releases(offline=offline)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        info = client.info()
        result = check_device(info.firmware_version, info.model, releases)
        state.differs |= result["status"] is Status.UPDATE_AVAILABLE
        return result

    state.each(
        run,
        lambda d: state.out.stdout.print(
            f"{d['status'].value}: installed {d['installed']}, latest {d['latest']}", markup=False
        ),
        exit_on_difference=exit_code,
    )


@app.command("download")
def download_command(ctx: typer.Context, version: str, offline: Offline = False) -> None:
    """Download an official release archive into the cache and record its SHA-256."""
    state = get_app(ctx)
    store = FirmwareStore()
    release = store.find(version, offline=offline)
    if state.dry_run:
        state.out.emit(planned("download", archive=release.archive, size=release.size))
        return
    with state.out.progress(release.archive, release.size) as tick:
        path = store.download(release, offline=offline, progress=tick)
    state.out.emit(
        {
            "status": Status.DOWNLOADED,
            "archive": str(path),
            "version": release.version,
            "integrity": "size and git object id match the upstream listing (not a signature)",
        },
        _print(state),
    )


@app.command("inspect")
def inspect_command(
    ctx: typer.Context,
    file: Path,
    model: Annotated[
        Model | None, typer.Option(help="Also check compatibility with this model.")
    ] = None,
) -> None:
    """Show an update image's container, target and locally computed SHA-256."""
    state = get_app(ctx)
    info = inspect_image(file)
    result = {
        **to_jsonable(info),
        "valid": info.valid,
        "sha256_note": "computed locally; upstream publishes no checksums",
    }
    if model is not None:
        try:
            check_compatibility(info, model)
            result["compatible"] = True
        except IncompatibleFirmwareError as exc:
            result.update(compatible=False, reason=str(exc))
    state.out.emit(
        result,
        lambda d: state.out.table(
            file.name, ["Field", "Value"], [[k, v] for k, v in d.items() if k != "chunks"]
        ),
    )
    if result.get("compatible") is False:
        raise typer.Exit(ExitCode.INCOMPATIBLE)


def _stage(
    state: App,
    client: UltimateClient,
    entry: DeviceEntry,
    image: Path,
    stage_dir: str | None,
    force: bool,
    version: str = "",
) -> dict[str, Any]:
    with client.ftp() as ftp:
        directory = resolve_stage_dir(ftp, stage_dir or state.fleet.stage_dir)
    info = client.info()
    record = UpgradeState.load(entry.name, entry.host)
    record.installed_before, record.target_version, record.image = (
        info.firmware_version,
        version,
        str(image),
    )
    try:
        check_compatibility(inspect_image(image), info.model)
    except IncompatibleFirmwareError as exc:
        record.status, record.detail = Status.INCOMPATIBLE, str(exc)
        if not state.dry_run:
            record.save()
        raise
    if state.dry_run:
        return planned(
            "stage", image=str(image), remote_dir=directory, device_model=info.model.value
        )
    with state.out.progress(f"{entry.name} {image.name}", image.stat().st_size) as tick:
        remote, digest = stage_image(
            client, image, stage_dir=directory, overwrite=force, progress=tick
        )
    record.status, record.remote_path, record.image_sha256, record.detail = (
        Status.STAGED,
        remote,
        digest,
        "",
    )
    record.save()
    return {
        "status": Status.STAGED,
        "remote_path": remote,
        "sha256": digest,
        "verified": "read back from the device and compared",
        "installed": False,
    }


@app.command("stage")
def stage_command(
    ctx: typer.Context,
    file: Path,
    stage_dir: StageDir = None,
    force: Annotated[
        bool, typer.Option("--force", help="Replace a file of the same name.")
    ] = False,
) -> None:
    """Upload an update image after checking it is for the device, then read it back.

    This only places the file on the device's storage. It installs nothing.
    """
    state = get_app(ctx)
    state.each(
        lambda client, entry: _stage(state, client, entry, file, stage_dir, force),
        _print(state),
        mutating=f"Stage {file.name}",
    )


def _verify(state: App, client: UltimateClient, entry: DeviceEntry, version: str) -> dict[str, Any]:
    matches, installed = verify_installed(client, version)
    record = UpgradeState.load(entry.name, entry.host)
    record.target_version = version
    record.status = Status.VERIFIED if matches else Status.FAILED
    record.detail = "" if matches else f"device reports {installed}"
    record.save()
    result: dict[str, Any] = {"status": record.status, "expected": version, "installed": installed}
    if record.backup and Path(record.backup).exists():
        backup = load_backup(Path(record.backup))
        plan = make_plan(backup.config, client.config_all(), include_device_specific=True)
        result["config_changes_since_backup"] = [
            {"setting": c.key, "before": c.desired, "now": c.current} for c in plan.changes
        ]
        result["settings_gone"] = plan.missing
        result["settings_new"] = sorted(set(plan.only_on_device) - set(backup.redacted))
    if not matches:
        raise VerificationError(
            f"{entry.name}: expected firmware {version}, the device reports {installed}"
        )
    return result


@app.command("verify")
def verify_command(
    ctx: typer.Context,
    version: Annotated[
        str, typer.Option("--version", help="The version that should be installed.")
    ],
) -> None:
    """Confirm the device reports the expected version and list configuration changes."""
    state = get_app(ctx)
    state.each(lambda client, entry: _verify(state, client, entry, version), _print(state))


@app.command("status")
def status_command(ctx: typer.Context) -> None:
    """Show the recorded upgrade state of each device (local; does not contact the device)."""
    state = get_app(ctx)
    rows = [UpgradeState.load(e.name, e.host) for e in state.targets()]
    state.out.emit(
        rows,
        lambda data: state.out.table(
            str(state_dir()),
            ["Device", "Status", "Before", "Target", "Staged at", "Detail"],
            [
                [
                    r.device,
                    r.status.value,
                    r.installed_before,
                    r.target_version,
                    r.remote_path,
                    r.detail,
                ]
                for r in data
            ],
        ),
    )


@app.command("upgrade")
def upgrade_command(
    ctx: typer.Context,
    version: Annotated[str, typer.Option("--version", help="The official release to move to.")],
    file: Annotated[
        Path | None, typer.Option("--file", help="Use this image instead of the official archive.")
    ] = None,
    stage_dir: StageDir = None,
    offline: Offline = False,
    wait: Annotated[
        float, typer.Option("--wait", help="Seconds to wait for the manual update, then verify.")
    ] = 0.0,
    backup_dir: Annotated[
        Path, typer.Option(help="Where the pre-upgrade configuration backup goes.")
    ] = Path("backups"),
    force: Annotated[
        bool, typer.Option("--force", help="Replace a staged file of the same name.")
    ] = False,
) -> None:
    """Guided upgrade: check, back up, fetch, verify, stage, then hand over for the manual step.

    The update itself is started and confirmed at the device. This command does not and
    cannot flash firmware, and it never power-cycles anything.
    """
    state = get_app(ctx)
    store = FirmwareStore()
    wanted = FirmwareVersion.parse(version)

    def run(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
        info = client.info()
        if info.version and info.version.release == wanted.release:
            raise DeviceSkipped(f"already on {info.firmware_version}")
        image = file
        if image is None:
            release = store.find(version, offline=offline)
            if state.dry_run and not store.archive_path(release).exists():
                return planned(
                    "upgrade",
                    installed=info.firmware_version,
                    target=version,
                    archive=release.archive,
                    downloaded=False,
                )
            image = store.extract_image(store.download(release, offline=offline), info.model)
        check_compatibility(inspect_image(image), info.model)
        if state.dry_run:
            return planned(
                "upgrade", installed=info.firmware_version, target=version, image=str(image)
            )
        backup_path = backup_dir / entry.name / f"pre-upgrade-{info.firmware_version}.json"
        atomic_write(backup_path, create_backup(client).dumps())
        result = _stage(state, client, entry, image, stage_dir, force, version)
        record = UpgradeState.load(entry.name, entry.host)
        record.backup, record.status = str(backup_path), Status.AWAITING_MANUAL_UPDATE
        record.save()
        result.update(status=record.status, backup=str(backup_path), next_steps=list(MANUAL_STEPS))
        if wait > 0:
            state.out.info(f"{entry.name}: waiting up to {wait:.0f}s for the manual update")
            matched, _installed = wait_for_version(
                client, version, timeout=wait, interval=min(5.0, max(0.2, wait / 20))
            )
            if matched:
                result.update(_verify(state, client, entry, version))
        return result

    def render(data: Any) -> None:
        _print(state)({k: v for k, v in data.items() if k != "next_steps"})
        if data.get("status") is Status.AWAITING_MANUAL_UPDATE:
            for number, step in enumerate(MANUAL_STEPS, 1):
                state.out.stdout.print(f"  {number}. {step}", markup=False)

    state.each(run, render, mutating=f"Stage firmware {version}")
