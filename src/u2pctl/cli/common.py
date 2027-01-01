"""Shared CLI plumbing: the per-invocation context, target handling and fleet reporting."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import typer

from ..client import UltimateClient
from ..exceptions import ConfigurationError, ExitCode
from ..fleet import DeviceEntry, DeviceSkipped, FleetConfig, run_fleet
from ..output import Output

Operation = Callable[[UltimateClient, DeviceEntry], Any]
Render = Callable[[Any], None]

GLOBAL_FLAGS = ("--all", "--json", "--quiet", "--verbose", "--no-color", "--dry-run", "--yes")
GLOBAL_VALUES = ("--host", "--device", "--config", "--timeout")
SHORT = {"-q": "--quiet", "-v": "--verbose", "-y": "--yes", "-j": "--json"}


def hoist_global_options(argv: list[str]) -> list[str]:
    """Move global options to the front so they work before or after the subcommand."""
    front: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(argv):
        arg = SHORT.get(argv[index], argv[index])
        name = arg.split("=", 1)[0]
        if arg == "--":
            rest.extend(argv[index:])
            break
        if arg in GLOBAL_FLAGS:
            front.append(arg)
        elif name in GLOBAL_VALUES:
            front.append(arg)
            if "=" not in arg and index + 1 < len(argv):
                index += 1
                front.append(argv[index])
        else:
            rest.append(argv[index])
        index += 1
    return front + rest


@dataclass
class App:
    """Everything a command needs from the global options."""

    out: Output
    config_path: Path | None = None
    hosts: list[str] = field(default_factory=list)
    devices: list[str] = field(default_factory=list)
    all_devices: bool = False
    timeout: float | None = None
    dry_run: bool = False
    yes: bool = False
    differs: bool = False
    _fleet: FleetConfig | None = None

    @property
    def fleet(self) -> FleetConfig:
        if self._fleet is None:
            self._fleet = FleetConfig.load(self.config_path)
        return self._fleet

    @property
    def timeout_seconds(self) -> float:
        return self.timeout if self.timeout is not None else self.fleet.timeout

    def targets(self) -> list[DeviceEntry]:
        return self.fleet.select(
            hosts=self.hosts, devices=self.devices, all_devices=self.all_devices
        )

    def confirm(self, question: str) -> None:
        """Ask before a destructive action. Without a terminal, ``--yes`` is required."""
        if self.yes or self.dry_run:
            return
        if not sys.stdin.isatty():
            raise ConfigurationError(f"{question} Refusing without --yes in a non-interactive run.")
        if not typer.confirm(question, err=True):
            raise typer.Exit(ExitCode.ERROR)

    def each(
        self,
        operation: Operation,
        render: Render | None = None,
        *,
        mutating: str = "",
        confirm_single: bool = False,
        exit_on_difference: bool = False,
    ) -> None:
        """Run ``operation`` on every target and report.

        One target prints its result directly. Several targets print one result per
        device plus a summary, and the exit code reports partial or total failure.
        ``mutating`` describes a change; it is confirmed before touching several devices.
        With ``exit_on_difference`` the exit code tells when an operation set ``differs``.
        """
        entries = self.targets()
        fleet_mode = self.all_devices or len(entries) > 1
        if mutating and (fleet_mode or confirm_single):
            names = ", ".join(e.name for e in entries)
            self.confirm(f"{mutating} on {len(entries)} device(s): {names}?")

        def run(entry: DeviceEntry) -> Any:
            with entry.client(self.timeout_seconds) as client:
                return operation(client, entry)

        if not fleet_mode:
            try:
                self.out.emit(run(entries[0]), render)
            except DeviceSkipped as exc:
                self.out.emit(
                    {"device": entries[0].name, "status": "skipped", "reason": str(exc)},
                    lambda d: self.out.stdout.print(f"skipped: {d['reason']}", markup=False),
                )
            self._exit_on_difference(exit_on_difference)
            return
        results = run_fleet(entries, run, concurrency=self.fleet.concurrency)
        counts = {s: sum(r.status == s for r in results) for s in ("ok", "failed", "skipped")}
        if self.out.json_mode:
            self.out.emit({"results": results, "summary": {**counts, "total": len(results)}})
        else:
            for result in results:
                self.out.stdout.print(
                    f"== {result.device} ({result.host}): {result.status}", markup=False
                )
                if result.status == "ok":
                    self.out.emit(result.data, render)
                else:
                    self.out.stdout.print(f"   {result.error}", markup=False)
        self.out.info(
            f"{counts['ok']} ok, {counts['failed']} failed, {counts['skipped']} skipped "
            f"of {len(results)} device(s)"
        )
        if counts["failed"] == len(results):
            worst = max(r.exit_code for r in results)
            raise typer.Exit(
                worst if len({r.exit_code for r in results}) == 1 else ExitCode.UNREACHABLE
            )
        if counts["failed"]:
            raise typer.Exit(ExitCode.PARTIAL_FAILURE)
        self._exit_on_difference(exit_on_difference)

    def _exit_on_difference(self, wanted: bool) -> None:
        if wanted and self.differs:
            raise typer.Exit(ExitCode.DIFFERENCES)


def get_app(ctx: typer.Context) -> App:
    app = ctx.find_root().obj
    assert isinstance(app, App)
    return app


def planned(action: str, **detail: Any) -> dict[str, Any]:
    """The result a command returns instead of acting when ``--dry-run`` is given."""
    return {"dry_run": True, "would": action, **detail}
