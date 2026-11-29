"""Tuning helpers that modify host state only with permission and always restore.

The only global state svbench changes is the cpufreq governor (default on, opt
out with ``--no-tune``), turbo state (only when explicitly requested) and its own
process priority.  Original values are recorded before writing and restored in
``finally`` and via an ``atexit`` hook.
"""

from __future__ import annotations

import atexit
import contextlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from svbench.config import RunConfig
from svbench.logging_utils import get_logger
from svbench.models import HardwareInfo

_LOG = get_logger(__name__)


@dataclass
class TuningSession:
    config: RunConfig
    hardware: HardwareInfo
    warnings: list[str] = field(default_factory=list)
    _original_governors: dict[str, str] = field(default_factory=dict)
    _original_turbo: tuple[Path, str] | None = None
    _original_nice: int | None = None
    _original_scheduler: tuple[int, object] | None = None
    _applied: bool = False
    _atexit_registered: bool = False
    applied_governor: str | None = None
    applied_turbo: bool | None = None

    def _is_root(self) -> bool:
        if os.name != "posix" or not hasattr(os, "geteuid"):
            return False
        return bool(os.geteuid() == 0)

    def apply(self) -> None:
        if self._applied or self.config.dry_run:
            return
        self._applied = True
        if not self._is_root():
            if self.config.tune:
                self.warnings.append(
                    "CPU governor was not changed (needs root); results reflect the current governor"
                )
            return
        if not self._atexit_registered:
            atexit.register(self.restore)
            self._atexit_registered = True

        if self.config.tune:
            governor_paths = sorted(
                str(p)
                for p in Path("/sys/devices/system/cpu").glob("cpu*/cpufreq/scaling_governor")
            )
            if not governor_paths:
                self.warnings.append(
                    "CPU governor was not changed (no writable cpufreq policy found); "
                    "results reflect the current governor"
                )
            for path_text in governor_paths:
                path = Path(path_text)
                try:
                    original = path.read_text(encoding="utf-8").strip()
                    available = (
                        (path.parent / "scaling_available_governors")
                        .read_text(encoding="utf-8")
                        .split()
                    )
                    if "performance" not in available:
                        continue
                    if original == "performance":
                        continue
                    path.write_text("performance", encoding="utf-8")
                    self._original_governors[path_text] = original
                except OSError as exc:
                    self.warnings.append(f"could not set performance governor on {path}: {exc}")
                    break
            if self._original_governors:
                _LOG.info(
                    "set performance governor on %d cpufreq policies", len(self._original_governors)
                )

        if self.config.turbo in {"on", "off"}:
            candidates = [
                (
                    Path("/sys/devices/system/cpu/intel_pstate/no_turbo"),
                    "0" if self.config.turbo == "on" else "1",
                ),
                (
                    Path("/sys/devices/system/cpu/cpufreq/boost"),
                    "1" if self.config.turbo == "on" else "0",
                ),
            ]
            for path, value in candidates:
                if not path.is_file():
                    continue
                try:
                    original = path.read_text(encoding="utf-8").strip()
                    path.write_text(value, encoding="utf-8")
                    self._original_turbo = (path, original)
                    self.applied_turbo = self.config.turbo == "on"
                    _LOG.info("set turbo %s via %s", self.config.turbo, path)
                    break
                except OSError as exc:
                    self.warnings.append(
                        f"could not set turbo {self.config.turbo} via {path}: {exc}"
                    )

        nice = getattr(os, "nice", None)
        if nice is not None:
            try:
                current_nice = nice(0)
                if current_nice > -20:
                    self._original_nice = current_nice
                    nice(-20)
            except (OSError, PermissionError) as exc:
                self.warnings.append(f"could not raise process priority: {exc}")

        if self.config.realtime:
            get_scheduler = getattr(os, "sched_getscheduler", None)
            get_param = getattr(os, "sched_getparam", None)
            set_scheduler = getattr(os, "sched_setscheduler", None)
            sched_fifo = getattr(os, "SCHED_FIFO", None)
            sched_param = getattr(os, "sched_param", None)
            if all(
                item is not None
                for item in (get_scheduler, get_param, set_scheduler, sched_fifo, sched_param)
            ):
                try:
                    policy = get_scheduler(0)  # type: ignore[misc]
                    param = get_param(0)  # type: ignore[misc]
                    self._original_scheduler = (policy, param)
                    set_scheduler(0, sched_fifo, sched_param(50))  # type: ignore[misc]
                    _LOG.info("enabled SCHED_FIFO priority 50 for the orchestrator")
                except (OSError, PermissionError) as exc:
                    self.warnings.append(f"could not enable SCHED_FIFO real-time priority: {exc}")
            else:
                self.warnings.append(
                    "SCHED_FIFO is unavailable on this platform; --realtime ignored"
                )

    def restore(self) -> None:
        if not self._applied:
            return
        for path_text, original in self._original_governors.items():
            try:
                Path(path_text).write_text(original, encoding="utf-8")
            except OSError as exc:
                _LOG.warning("could not restore governor on %s: %s", path_text, exc)
        self._original_governors.clear()
        self.applied_governor = None
        if self._original_turbo:
            path, original = self._original_turbo
            try:
                path.write_text(original, encoding="utf-8")
            except OSError as exc:
                _LOG.warning("could not restore turbo setting %s: %s", path, exc)
            self._original_turbo = None
        if self._original_scheduler is not None:
            set_scheduler = getattr(os, "sched_setscheduler", None)
            if set_scheduler is not None:
                policy, param = self._original_scheduler
                with contextlib.suppress(OSError, PermissionError):
                    set_scheduler(0, policy, param)
            self._original_scheduler = None
        nice = getattr(os, "nice", None)
        if self._original_nice is not None and nice is not None:
            with contextlib.suppress(OSError):
                nice(self._original_nice - nice(0))
            self._original_nice = None
        self._applied = False

    def __enter__(self) -> TuningSession:
        self.apply()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.restore()
