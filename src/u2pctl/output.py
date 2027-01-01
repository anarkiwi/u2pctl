"""Presentation: JSON on stdout for machines, Rich tables for people, diagnostics on stderr."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from rich import filesize
from rich.console import Console
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn
from rich.table import Table

from .models import to_jsonable

LOG_INTERVAL = 10.0


class Meter:
    """Count, rate and time left of a long operation, optionally with the bytes moved.

    A terminal gets a live bar; otherwise a line is logged every ``LOG_INTERVAL`` seconds.
    With no console it is silent.
    """

    def __init__(
        self,
        console: Console | None,
        description: str,
        total: int | None,
        unit: str,
        total_bytes: int | None,
    ) -> None:
        self._console = console
        self._description = description
        self._unit = unit
        self._total_bytes = total_bytes
        self._bytes = 0
        self._logged = time.monotonic()
        self.display = Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            TextColumn("{task.fields[status]}", markup=False),
            console=console,
            transient=True,
            disable=console is None or not console.is_terminal,
        )
        self._task = self.display.add_task(description, total=total, status="")

    def step(self) -> None:
        task = self.display.tasks[0]
        self.display.advance(self._task)
        if task.total is not None and task.completed > task.total:
            self.display.update(self._task, total=task.completed)
        self._refresh()

    def add_bytes(self, count: int) -> None:
        self._bytes += count
        self._refresh()

    def status(self) -> str:
        task = self.display.tasks[0]
        total = "" if task.total is None else f"/{int(task.total)}"
        parts = [f"{int(task.completed)}{total} {self._unit}"]
        if task.speed:
            parts.append(f"{task.speed:.1f} {self._unit}/s")
        if self._total_bytes is not None:
            parts.append(f"{filesize.decimal(self._bytes)}/{filesize.decimal(self._total_bytes)}")
        if task.time_remaining is not None:
            parts.append(f"ETA {timedelta(seconds=int(task.time_remaining))}")
        return ", ".join(parts)

    def log(self) -> None:
        if self._console is not None and not self._console.is_terminal:
            self._console.print(f"{self._description}: {self.status()}", markup=False)

    def _refresh(self) -> None:
        self.display.update(self._task, status=self.status())
        if time.monotonic() - self._logged >= LOG_INTERVAL:
            self._logged = time.monotonic()
            self.log()


@dataclass
class Output:
    json_mode: bool = False
    quiet: bool = False
    verbose: bool = False
    no_color: bool = False

    def __post_init__(self) -> None:
        self.stdout = Console(no_color=self.no_color or None, highlight=False, soft_wrap=True)
        self.stderr = Console(
            stderr=True, no_color=self.no_color or None, highlight=False, soft_wrap=True
        )

    def emit(self, data: Any, render: Callable[[Any], None] | None = None) -> None:
        """Print a result: as JSON in JSON mode, otherwise through ``render``."""
        if self.json_mode:
            sys.stdout.write(json.dumps(to_jsonable(data), indent=2) + "\n")
        elif render is not None:
            render(data)
        elif isinstance(data, str):
            self.stdout.print(data, markup=False)
        else:
            self.stdout.print_json(json.dumps(to_jsonable(data)))

    def info(self, message: str) -> None:
        if not self.quiet:
            self.stderr.print(message, markup=False)

    def debug(self, message: str) -> None:
        if self.verbose:
            self.stderr.print(message, markup=False, style="dim")

    def warn(self, message: str) -> None:
        self.stderr.print(f"warning: {message}", markup=False, style="yellow")

    def error(self, message: str) -> None:
        self.stderr.print(f"error: {message}", markup=False, style="red")

    def table(self, title: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
        table = Table(title=title or None, title_justify="left")
        for column in columns:
            table.add_column(column)
        for row in rows:
            table.add_row(*("" if cell is None else str(cell) for cell in row))
        self.stdout.print(table)

    def fields(self, data: Any) -> None:
        """Print a mapping as ``key: value`` lines."""
        for key, value in to_jsonable(data).items():
            if isinstance(value, list | dict):
                value = json.dumps(value) if value else "-"
            self.stdout.print(f"{key.replace('_', ' ')}: {value}", markup=False)

    @contextmanager
    def progress(self, description: str, total: int | None) -> Iterator[Callable[[int], None]]:
        """A byte-count progress bar on stderr; silent in quiet or JSON mode."""
        if self.quiet or self.json_mode or not self.stderr.is_terminal:
            yield lambda _count: None
            return
        with Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            console=self.stderr,
            transient=True,
        ) as meter:
            task = meter.add_task(description, total=total)
            yield lambda count: meter.advance(task, count)

    @contextmanager
    def counter(
        self, description: str, total: int | None, unit: str, total_bytes: int | None = None
    ) -> Iterator[Meter]:
        """A :class:`Meter` on stderr; silent in quiet or JSON mode."""
        silent = self.quiet or self.json_mode
        meter = Meter(None if silent else self.stderr, description, total, unit, total_bytes)
        with meter.display:
            yield meter
        meter.log()
