"""Progress display with an optional rich UI and a no-dependency fallback."""

from __future__ import annotations

import sys
from typing import Any, TextIO

try:  # pragma: no cover - optional import
    from rich.console import Console
    from rich.progress import (
        BarColumn,
        Progress,
        SpinnerColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )

    _RICH = True
except Exception:  # pragma: no cover
    _RICH = False


class ProgressReporter:
    def __init__(self, *, quiet: bool = False, stream: TextIO | None = None) -> None:
        self.quiet = quiet
        self.stream = stream or sys.stderr
        self._rich_progress: Progress | None = None
        self._task_id: Any = None
        self._stage = ""
        self._stage_label = ""
        self._last_line_len = 0
        self._enabled = not quiet and self.stream.isatty()
        self._finished = 0
        self._total = 1
        self._stage_started = 0.0

    def __enter__(self) -> ProgressReporter:
        if self.quiet:
            return self
        if _RICH and self._enabled:
            self._rich_progress = Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(bar_width=32),
                TextColumn("{task.percentage:>3.0f}%"),
                TimeElapsedColumn(),
                TimeRemainingColumn(),
                console=Console(file=self.stream, force_terminal=True),
                transient=True,
            )
            self._rich_progress.start()
            self._task_id = self._rich_progress.add_task("starting", total=100)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._rich_progress:
            self._rich_progress.stop()
        elif self._enabled and self._last_line_len:
            self.stream.write("\n")
            self.stream.flush()

    def set_total(self, total: int) -> None:
        self._total = max(1, total)

    def callback(self, name: str, fraction: float | None, detail: str) -> None:
        if self.quiet:
            return
        if name and fraction is None:
            self._stage = name
            self._stage_label = detail or name
            import time

            self._stage_started = time.monotonic()
        if name and fraction is not None and fraction >= 1.0:
            self._finished += 1
        if self._rich_progress and self._task_id is not None:
            description = f"[{min(self._finished, self._total)}/{self._total}] {self._stage_label or 'benchmark'}"
            if detail and detail != self._stage_label:
                description += f" - {detail}"
            self._rich_progress.update(self._task_id, description=description)
            if fraction is not None:
                overall = (
                    (self._finished - (1 if name and fraction >= 1.0 else 0) + fraction)
                    / self._total
                    * 100
                )
                self._rich_progress.update(self._task_id, completed=max(0.0, min(100.0, overall)))
            return
        if not self._enabled:
            return
        if fraction is None:
            line = f"[{min(self._finished + 1, self._total)}/{self._total}] {self._stage_label or 'benchmark'}"
            self._write_line(line)
        else:
            completed = self._finished - (1 if name and fraction >= 1.0 else 0)
            width = 24
            filled = int(width * fraction)
            bar = "#" * filled + "-" * (width - filled)
            import time

            elapsed = (
                max(0.0, time.monotonic() - self._stage_started) if self._stage_started else 0.0
            )
            eta = elapsed * (1.0 - fraction) / fraction if fraction > 0.02 else 0.0
            eta_text = f" ETA {eta:4.0f}s" if eta > 0.5 else ""
            line = (
                f"[{min(completed + 1, self._total)}/{self._total}] {self._stage_label or 'benchmark'} "
                f"[{bar}] {fraction*100:3.0f}%{eta_text}"
            )
            self._write_line(line)
        if name and fraction is not None and fraction >= 1.0:
            self.stream.write("\n")
            self.stream.flush()
            self._last_line_len = 0

    def _write_line(self, line: str) -> None:
        padding = max(0, self._last_line_len - len(line))
        self.stream.write("\r" + line + " " * padding)
        self.stream.flush()
        self._last_line_len = len(line)
