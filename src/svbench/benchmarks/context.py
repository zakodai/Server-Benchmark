"""Execution context shared by benchmarks."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

from svbench.config import RunConfig
from svbench.logging_utils import get_logger
from svbench.models import Category, EnvironmentInfo, HardwareInfo
from svbench.paths import ensure_dir
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)


@dataclass
class ProgressSink:
    """Minimal progress interface; the reporter package provides the rich one."""

    callback: Callable[[str, float | None, str], None] | None = None
    on_total: Callable[[int], None] | None = None

    def set_total(self, total: int) -> None:
        """Optional overall stage count hint for progress implementations."""
        if self.on_total:
            self.on_total(total)

    def stage(self, name: str, detail: str = "") -> None:
        if self.callback:
            self.callback(name, None, detail)

    def update(self, fraction: float, detail: str = "") -> None:
        if self.callback:
            self.callback("", max(0.0, min(1.0, fraction)), detail)

    def finish(self, name: str, detail: str = "") -> None:
        if self.callback:
            self.callback(name, 1.0, detail)


@dataclass
class RunContext:
    config: RunConfig
    hardware: HardwareInfo
    environment: EnvironmentInfo
    runner: CommandRunner
    fs: HostFS
    workdir: Path
    progress: ProgressSink = field(default_factory=ProgressSink)
    run_id: str = "run"
    warnings: list[str] = field(default_factory=list)

    @property
    def platform_is_linux(self) -> bool:
        return os.name == "posix"

    @property
    def runs(self) -> int:
        return self.config.effective_runs

    @property
    def warmup_runs(self) -> int:
        return self.config.settings.warmup

    def duration(self, category: Category) -> float:
        return self.config.category_duration(category)

    def run_dir(self, benchmark_id: str) -> Path:
        path = self.workdir / benchmark_id
        ensure_dir(path)
        return path

    def available_cpus(self) -> list[int]:
        """Return CPUs this process may use, honouring cgroup affinity."""
        get_affinity = getattr(os, "sched_getaffinity", None)
        if get_affinity is not None:
            try:
                return sorted(get_affinity(0))
            except OSError:
                pass
        affinity = self.hardware.virtualization.cpu_affinity
        if affinity:
            cpus: list[int] = []
            try:
                for part in affinity.split(","):
                    if "-" in part:
                        start, end = part.split("-", 1)
                        cpus.extend(range(int(start), int(end) + 1))
                    elif part.strip():
                        cpus.append(int(part))
                if cpus:
                    return cpus
            except ValueError:
                pass
        count = os.cpu_count() or 1
        return list(range(count))

    def pick_cpu(self) -> int | None:
        if not self.config.pin:
            return None
        cpus = self.available_cpus()
        if not cpus:
            return None
        # Use the last CPU in the allowed set to avoid CPU 0 housekeeping work.
        return cpus[-1]

    @contextmanager
    def pinned_to(self, cpu: int | None) -> Iterator[None]:
        set_affinity = getattr(os, "sched_setaffinity", None)
        get_affinity = getattr(os, "sched_getaffinity", None)
        if cpu is None or set_affinity is None or get_affinity is None:
            yield
            return
        try:
            original = get_affinity(0)
        except OSError:
            yield
            return
        try:
            set_affinity(0, {cpu})
            yield
        finally:
            with suppress(OSError):
                set_affinity(0, original)

    def taskset_prefix(self, cpu: int | None = None, *, threads: int | None = None) -> list[str]:
        if not self.config.pin:
            return []
        taskset = shutil.which("taskset")
        if taskset is None:
            return []
        if cpu is not None:
            return [taskset, "-c", str(cpu)]
        if threads:
            cpus = self.available_cpus()[:threads]
            return [taskset, "-c", ",".join(str(c) for c in cpus)]
        return []

    def make_temp_dir(self, prefix: str, base: Path | None = None) -> Path:
        parent = base or self.workdir
        ensure_dir(parent)
        return Path(tempfile.mkdtemp(prefix=f"svbench-{prefix}-", dir=parent))

    def cgroup_cores(self) -> int | None:
        quota = self.hardware.virtualization.cpu_quota_cores
        if quota:
            return max(1, int(quota))
        return None

    def worker_count(self, cap: int | None = None) -> int:
        cpus = self.available_cpus()
        physical = self.hardware.cpu.physical_cores
        count = min(len(cpus), physical) if physical else len(cpus)
        cgroup = self.cgroup_cores()
        if cgroup:
            count = min(count, cgroup)
        if cap:
            count = min(count, cap)
        return max(1, count)


def sanitize_benchmark_id(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "-", value).strip("-") or "benchmark"
