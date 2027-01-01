"""Presentation: JSON on stdout for machines, Rich tables for people, diagnostics on stderr."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from rich.console import Console
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn
from rich.table import Table

from .models import to_jsonable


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
