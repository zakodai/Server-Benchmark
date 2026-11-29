"""Storage benchmarks driven by fio with strict non-destructive defaults.

Safety model
------------
* By default fio is invoked with ``--readonly`` and an existing target.  If the
  process runs as root and no target is supplied, the root disk is read
  read-only through ``/dev/<disk>``.
* ``--allow-write`` creates a brand-new temporary file in ``--disk-dir`` and
  never touches an existing file.  It is deleted afterwards.
* ``--destructive`` is the only path that writes a raw block device.  It also
  requires ``--confirm DESTROY``, refuses mounted/root devices, and writes only
  a bounded region away from the first GiB.
* fio itself is invoked with ``--allow_file_create=0`` and read workloads carry
  ``--readonly``; no svbench code opens a device for writing on the read path.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from svbench.benchmarks.base import Benchmark, MetricSpec, PlanItem, Sampler, SkippedBenchmark
from svbench.benchmarks.context import RunContext
from svbench.errors import SafetyError
from svbench.logging_utils import get_logger
from svbench.models import BenchmarkResult, StorageDevice, make_metric

_LOG = get_logger(__name__)

_MIB = 1024 * 1024
_GIB = 1024 * _MIB
_MAX_TEMP_GIB = 8
_READ_WEIGHTS = {
    "read.seq_1m_q1.mb_s": 0.12,
    "read.seq_1m_q32.mb_s": 0.08,
    "read.rand_4k_q1.iops": 0.18,
    "read.rand_4k_q1.p50_us": 0.10,
    "read.rand_4k_q1.p99_us": 0.04,
    "read.rand_4k_q32.iops": 0.18,
    "read.rand_4k_q32.p50_us": 0.03,
    "read.rand_4k_q32.p99_us": 0.04,
}
_WRITE_WEIGHTS = {
    "write.seq_1m_q1.mb_s": 0.05,
    "write.rand_4k_q1.iops": 0.06,
    "write.rand_4k_q1.p50_us": 0.03,
    "write.rand_4k_q32.iops": 0.06,
    "write.rand_4k_q32.p99_us": 0.03,
}


@dataclass
class StorageTarget:
    path: Path
    kind: str  # raw, file
    device_class: str
    region_bytes: int
    writable: bool = False
    device_name: str | None = None
    cleanup: bool = False
    description: str = ""
    direct_capable: bool = True
    offset_bytes: int = 0
    fill_rate_mb_s: float | None = None


def _mount_guard(ctx: RunContext, device_name: str) -> None:
    """Refuse to write a device that is mounted, an ancestor of a mount, or root.

    A physical disk can appear "unmounted" while an LVM/MD/DM child is mounted.
    Resolve mount sources and walk sysfs holders before allowing destructive
    writes, so a physical disk backing the root filesystem is always refused.
    """
    matches = []
    for disk in ctx.hardware.storage:
        if disk.name == device_name:
            matches.append(disk)
    for disk in matches:
        if disk.is_root_device:
            raise SafetyError(f"refusing destructive writes to root device /dev/{device_name}")
        if disk.mountpoints:
            raise SafetyError(
                f"refusing destructive writes to /dev/{device_name}: mounted at {', '.join(disk.mountpoints)}"
            )

    mounted_names: set[str] = set()
    for line in (ctx.fs.read_text("/proc/mounts") or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        source, mountpoint = parts[0], parts[1]
        if not source.startswith("/dev/"):
            continue
        names = {Path(source).name}
        try:
            names.add(Path(source).resolve().name)
        except OSError:
            pass
        mounted_names.update(names)
        if device_name in names:
            raise SafetyError(
                f"refusing destructive writes: /dev/{device_name} is mounted at {mountpoint}"
            )
        if any(
            name.startswith(device_name) and re.fullmatch(r"p?\d+[a-z]?", name[len(device_name) :])
            for name in names
        ):
            raise SafetyError(
                f"refusing destructive writes: partition of /dev/{device_name} is mounted at {mountpoint}"
            )

    # Defence in depth: a child DM/MD device may sit on top of this disk.
    holder_patterns = [
        f"/sys/block/{device_name}/holders/*",
        f"/sys/class/block/{device_name}/holders/*",
        f"/sys/block/{device_name}/{device_name}p*/holders/*",
        f"/sys/class/block/{device_name}/{device_name}p*/holders/*",
    ]
    for pattern in holder_patterns:
        for holder_path in ctx.fs.glob(pattern):
            holder = Path(holder_path).name
            if holder in mounted_names or any(name.startswith(holder) for name in mounted_names):
                raise SafetyError(
                    f"refusing destructive writes to /dev/{device_name}: mounted child device "
                    f"{holder} depends on this disk (LVM/MD/DM)"
                )


def _parse_mount_sources(ctx: RunContext) -> set[str]:
    sources: set[str] = set()
    for line in (ctx.fs.read_text("/proc/mounts") or "").splitlines():
        parts = line.split()
        if parts and parts[0].startswith("/dev/"):
            sources.add(parts[0][5:])
    return sources


def _device_for_name(ctx: RunContext, name: str) -> StorageDevice | None:
    return next((d for d in ctx.hardware.storage if d.name == name), None)


def _stat_size(path: Path) -> int | None:
    try:
        info = path.stat()
    except OSError:
        return None
    if info.st_size:
        return info.st_size
    # Block devices typically report st_size == 0; BLKGETSIZE64 via ioctl has
    # a fixed 64-bit result.  Only attempt on Linux.
    if os.name == "posix" and hasattr(os, "open") and hasattr(__import__("fcntl"), "ioctl"):
        try:
            import fcntl
            import struct

            fd = os.open(path, os.O_RDONLY)
            try:
                ioctl = cast(Any, fcntl).ioctl
                raw = ioctl(fd, 0x80081272, b"\x00" * 8)
                return int(struct.unpack("Q", raw)[0])
            finally:
                os.close(fd)
        except OSError:
            return None
    return None


def _free_bytes(path: Path) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def _select_existing_target(ctx: RunContext) -> StorageTarget | None:
    config = ctx.config
    if config.disk_test_file:
        path = Path(config.disk_test_file).expanduser()
        if not path.is_file():
            return None
        device = ctx.hardware.primary_disk()
        region = min(path.stat().st_size, max(512 * _MIB, config.settings.storage_file_mib * _MIB))
        return StorageTarget(
            path=path,
            kind="file",
            device_class=device.device_class if device else "unspecified",
            region_bytes=region,
            writable=False,
            device_name=device.name if device else None,
            description="existing test file (read-only)",
        )
    if config.disk_device:
        path = Path(config.disk_device)
        if not path.exists():
            return None
        name = path.resolve().name
        device = _device_for_name(ctx, name)
        region = max(512 * _MIB, config.settings.storage_file_mib * _MIB)
        size = (device.size_bytes if device and device.size_bytes else _stat_size(path)) or region
        offset = 0
        if config.destructive:
            # Keep destructive writes away from partition tables and use a
            # bounded region even when destructive mode is explicit.
            offset = min(1 * _GIB, max(0, size // 10))
            region = min(region, max(4 * _MIB, size - offset))
        else:
            region = min(region, max(64 * _MIB, size))
        return StorageTarget(
            path=path,
            kind="raw",
            device_class=(device.device_class if device else "unspecified"),
            region_bytes=region,
            writable=config.destructive,
            device_name=name,
            offset_bytes=offset,
            description="raw block device read-only"
            if not config.destructive
            else "raw block device (DESTRUCTIVE)",
        )
    if ctx.environment.is_root:
        primary = ctx.hardware.primary_disk()
        if primary and primary.name and not primary.virtual:
            path = Path(f"/dev/{primary.name}")
            if path.exists():
                region = min(
                    primary.size_bytes or (2 * _GIB),
                    max(512 * _MIB, config.settings.storage_file_mib * _MIB),
                )
                return StorageTarget(
                    path=path,
                    kind="raw",
                    device_class=primary.device_class,
                    region_bytes=region,
                    writable=False,
                    device_name=primary.name,
                    description="root disk raw read-only (auto-selected)",
                )
    return None


def _prepare_temp_target(ctx: RunContext) -> StorageTarget:
    directory = Path(ctx.config.disk_dir).expanduser() if ctx.config.disk_dir else ctx.workdir
    if not directory.exists():
        raise SkippedBenchmark(f"storage write directory does not exist: {directory}")
    if not directory.is_dir():
        raise SkippedBenchmark(f"storage write path is not a directory: {directory}")
    free = _free_bytes(directory)
    desired = ctx.config.settings.storage_file_mib * _MIB
    size = min(desired, max(64 * _MIB, int(free * 0.20)), _MAX_TEMP_GIB * _GIB)
    if free < size + 512 * _MIB:
        raise SkippedBenchmark(
            f"not enough free space in {directory}: need at least {size / _GIB:.1f} GiB plus headroom"
        )
    descriptor, temp_name = tempfile.mkstemp(prefix="svbench-io-", suffix=".dat", dir=directory)
    path = Path(temp_name)
    fill_started = time.perf_counter()
    try:
        try:
            if hasattr(os, "posix_fallocate"):
                os.posix_fallocate(descriptor, 0, size)
            else:
                raise OSError("posix_fallocate unavailable")
        except OSError:
            chunk = b"\x00" * (8 * _MIB)
            remaining = size
            while remaining > 0:
                written = os.write(descriptor, chunk[: min(len(chunk), remaining)])
                if written <= 0:
                    raise
                remaining -= written
        os.fsync(descriptor)
    except OSError:
        os.close(descriptor)
        path.unlink(missing_ok=True)
        raise
    os.close(descriptor)
    fill_elapsed = max(1e-9, time.perf_counter() - fill_started)
    device = ctx.hardware.primary_disk()
    return StorageTarget(
        path=path,
        kind="file",
        device_class=device.device_class if device else "unspecified",
        region_bytes=size,
        writable=True,
        device_name=device.name if device else None,
        cleanup=True,
        description=f"temporary write test file in {directory}",
        fill_rate_mb_s=round(size / 1_000_000 / fill_elapsed, 2),
    )


def _build_target(ctx: RunContext) -> StorageTarget:
    if ctx.config.allow_write and not ctx.config.destructive:
        return _prepare_temp_target(ctx)
    target = _select_existing_target(ctx)
    if target is None:
        raise SkippedBenchmark(
            "no storage target. Provide --disk-device /dev/nvme0n1 for raw read-only tests, "
            "--disk-test-file FILE for an existing file, or --allow-write --disk-dir DIR "
            "for a safe temporary write test."
        )
    if target.writable and target.device_name:
        _mount_guard(ctx, target.device_name)
    return target


def _find_json(text: str) -> dict[str, Any]:
    from typing import cast

    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in fio output")
    return cast(dict[str, Any], json.loads(text[start:]))


def _lat(payload: Mapping[str, Any], percentile_key: str) -> float | None:
    lat = payload.get("lat_ns")
    if not isinstance(lat, dict):
        return None
    values = lat.get("percentile")
    if not isinstance(values, dict):
        return None
    for key, value in values.items():
        try:
            if abs(float(key) - float(percentile_key)) < 0.01 and isinstance(value, int | float):
                return float(value) / 1000.0
        except (TypeError, ValueError):
            continue
    return None


def _job_stats(payload: Mapping[str, Any]) -> dict[str, float | None]:
    jobs = payload.get("jobs")
    if not isinstance(jobs, list) or not jobs or not isinstance(jobs[0], dict):
        raise ValueError("fio JSON has no jobs")
    job = jobs[0]
    stats: dict[str, float | None] = {}
    for direction in ("read", "write"):
        block = job.get(direction)
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("iops"), int | float):
            stats[f"{direction}_iops"] = float(block["iops"])
        if isinstance(block.get("bw_bytes"), int | float):
            stats[f"{direction}_mb_s"] = float(block["bw_bytes"]) / 1_000_000.0
        for pct in ("50", "95", "99", "99.9"):
            value = _lat(block, pct)
            if value is not None:
                suffix = pct.replace(".", "_")
                stats[f"{direction}_p{suffix}_us"] = value
    return stats


@dataclass
class Workload:
    key: str
    rw: str
    block: str
    qd: int
    direction: str
    description: str
    read_fraction: float = 1.0
    extra: list[str] = field(default_factory=list)
    scored: bool = True
    buffered: bool = False

    def command(
        self, fio: str, target: StorageTarget, duration: float, warmup: bool = False
    ) -> list[str]:
        runtime = max(1, int(math.ceil(duration)))
        # Keep this command deliberately minimal. Every added global fio flag
        # is another version/parse compatibility risk; only options required
        # for the measurement or safety are included.
        args = [
            fio,
            f"--name=svbench-{self.key.replace('.', '-')}",
            f"--filename={target.path}",
            f"--rw={self.rw}",
            f"--bs={self.block}",
            f"--iodepth={self.qd}",
            "--numjobs=1",
            "--ioengine=libaio",
            f"--direct={0 if self.buffered else 1}",
            "--time_based",
            f"--runtime={runtime}",
            f"--size={target.region_bytes}",
            f"--offset={target.offset_bytes}",
            "--allow_file_create=0",
            "--output-format=json",
        ]
        if self.direction == "read" and self.read_fraction >= 1.0:
            args.append("--readonly")
        if self.rw == "randrw":
            args.append("--rwmixread=70")
        args.extend(self.extra)
        if warmup:
            args = [arg for arg in args if not arg.startswith("--runtime=")]
            args.append("--runtime=1")
        return args


def _workloads(ctx: RunContext, writable: bool) -> list[Workload]:
    profile = ctx.config.profile
    read: list[Workload] = [
        Workload("read.seq_1m_q1", "read", "1m", 1, "read", "sequential read, 1 MiB, QD1"),
        Workload("read.seq_1m_q32", "read", "1m", 32, "read", "sequential read, 1 MiB, QD32"),
        Workload("read.rand_4k_q1", "randread", "4k", 1, "read", "random read, 4 KiB, QD1"),
        Workload("read.rand_4k_q32", "randread", "4k", 32, "read", "random read, 4 KiB, QD32"),
    ]
    qds = set(ctx.config.settings.storage_queue_depths)
    for qd in sorted(qds - {1, 32}):
        read.append(
            Workload(
                f"read.rand_4k_q{qd}",
                "randread",
                "4k",
                qd,
                "read",
                f"random read, 4 KiB, QD{qd}",
                scored=False,
            )
        )
    if profile == "deep":
        read.append(
            Workload(
                "read.buffered_seq_1m",
                "read",
                "1m",
                1,
                "read",
                "buffered sequential read (cache behaviour)",
                scored=False,
                buffered=True,
            )
        )
    write: list[Workload] = []
    if writable:
        write = [
            Workload("write.seq_1m_q1", "write", "1m", 1, "write", "sequential write, 1 MiB, QD1"),
            Workload(
                "write.seq_1m_q32",
                "write",
                "1m",
                32,
                "write",
                "sequential write, 1 MiB, QD32",
                scored=False,
            ),
            Workload("write.rand_4k_q1", "randwrite", "4k", 1, "write", "random write, 4 KiB, QD1"),
            Workload(
                "write.rand_4k_q32", "randwrite", "4k", 32, "write", "random write, 4 KiB, QD32"
            ),
            Workload(
                "mixed.randrw_70_30_4k_q32",
                "randrw",
                "4k",
                32,
                "mixed",
                "mixed 70% read / 30% write, 4 KiB, QD32",
                read_fraction=0.7,
                scored=False,
            ),
            Workload(
                "write.fsync_4k_q1",
                "write",
                "4k",
                1,
                "write",
                "4 KiB write + fsync, QD1",
                extra=["--fsync=1"],
                scored=False,
            ),
        ]
    return read + write


def _specs_for(workload: Workload) -> list[MetricSpec]:
    specs: list[MetricSpec] = []
    direction = workload.direction
    prefix = f"disk.{workload.key}"
    if workload.rw in {"read", "write"}:
        unit = "MB/s"
        key = f"{prefix}.mb_s"
        specs.append(
            MetricSpec(
                key=key,
                name=f"{workload.description} throughput",
                unit=unit,
                direction="higher",
                weight=(_READ_WEIGHTS if direction == "read" else _WRITE_WEIGHTS).get(
                    key.removeprefix("disk."), 0.0
                ),
                scored=workload.scored,
                source="fio",
                min_value=0.001,
                max_value=1_000_000.0,
                metadata={"workload": workload.key},
            )
        )
    else:
        key = f"{prefix}.iops"
        specs.append(
            MetricSpec(
                key=key,
                name=f"{workload.description} IOPS",
                unit="IOPS",
                direction="higher",
                weight=(_READ_WEIGHTS if direction == "read" else _WRITE_WEIGHTS).get(
                    key.removeprefix("disk."), 0.0
                ),
                scored=workload.scored,
                source="fio",
                min_value=0.001,
                max_value=20_000_000.0,
                metadata={"workload": workload.key},
            )
        )
    for _pct, label in (("50", "p50"), ("95", "p95"), ("99", "p99"), ("99_9", "p99.9")):
        key = f"{prefix}.{label}_us"
        weight = 0.0
        if workload.scored:
            weight = (_READ_WEIGHTS if direction == "read" else _WRITE_WEIGHTS).get(
                key.removeprefix("disk."), 0.0
            )
        specs.append(
            MetricSpec(
                key=key,
                name=f"{workload.description} {label} latency",
                unit="us",
                direction="lower",
                weight=weight,
                scored=workload.scored and weight > 0,
                source="fio",
                min_value=0.001,
                max_value=100_000_000.0,
                metadata={"workload": workload.key, "percentile": label},
            )
        )
    return specs


class StorageBenchmark(Benchmark):
    id = "storage.fio"
    category = "storage"
    name = "Storage matrix (fio)"
    description = "fio sequential/random read matrix; writes only with explicit opt-in"
    external_tools = ("fio",)

    def _tool(self, ctx: RunContext) -> str | None:
        tool = ctx.environment.tool("fio")
        if tool and tool.available and tool.path:
            return tool.path
        return None

    def _target_preview(self, ctx: RunContext) -> StorageTarget | None:
        try:
            if ctx.config.allow_write and not ctx.config.destructive:
                directory = (
                    Path(ctx.config.disk_dir).expanduser() if ctx.config.disk_dir else ctx.workdir
                )
                primary = ctx.hardware.primary_disk()
                return StorageTarget(
                    path=directory / "svbench-io-<random>.dat",
                    kind="file",
                    device_class=primary.device_class if primary else "unspecified",
                    region_bytes=ctx.config.settings.storage_file_mib * _MIB,
                    writable=True,
                    description=f"new temporary file in {directory}",
                )
            return _select_existing_target(ctx)
        except Exception:
            return None

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        if not _storage_supported():
            return False, "storage benchmarks require Linux (fio + block devices)"
        if self._tool(ctx) is None:
            return (
                False,
                "fio is not installed; install it with: apt-get install fio (or dnf install fio)",
            )
        target = self._target_preview(ctx)
        if target is None:
            return False, (
                "no safe storage target. Use --disk-device /dev/nvme0n1 (read-only, root) "
                "or --allow-write --disk-dir /var/tmp for a temporary file."
            )
        if target.kind == "raw" and not os.access(target.path, os.R_OK):
            return False, (
                f"cannot read {target.path} (raw device tests usually require root); "
                "use --allow-write --disk-dir for a user-space test"
            )
        return True, ""

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        fio = self._tool(ctx) or "fio"
        target = self._target_preview(ctx)
        if target is None:
            return [PlanItem(description="storage matrix skipped: no target", builtin=False)]
        workloads = _workloads(ctx, writable=ctx.config.allow_write or ctx.config.destructive)
        items: list[PlanItem] = []
        for workload in workloads:
            command = workload.command(fio, target, ctx.duration("storage"))
            items.append(
                PlanItem(
                    description=f"{workload.description} {'(unscored)' if not workload.scored else ''}",
                    argv=command,
                    notes=[
                        f"target: {target.description}",
                        "read-only" if workload.rw == "read" else "writes enabled",
                    ],
                )
            )
        items.append(
            PlanItem(
                description="fio jobs are repeated per profile; warm-up runs are discarded",
                builtin=False,
            )
        )
        return items

    def run(self, ctx: RunContext) -> BenchmarkResult:
        result = self.new_result()
        fio_tool = ctx.environment.tool("fio")
        if fio_tool is None or not fio_tool.available or not fio_tool.path:
            raise SkippedBenchmark("fio is not installed")
        fio = fio_tool.path
        target = _build_target(ctx)
        writable = target.writable
        result.metadata.update(
            {
                "engine": "fio",
                "fio_version": fio_tool.version,
                "target": str(target.path),
                "target_type": target.kind,
                "target_description": target.description,
                "device_class": target.device_class,
                "device_name": target.device_name,
                "region_bytes": target.region_bytes,
                "write_enabled": writable,
                "destructive": ctx.config.destructive,
                "direct_io": True,
            }
        )
        if not writable:
            result.warnings.append(
                "storage is read-only: write workloads require --allow-write (temporary file) "
                "or --destructive (unmounted raw device)"
            )
        if target.cleanup:
            result.metadata["cleanup"] = "temporary file deleted after run"
        if ctx.config.drop_caches:
            _drop_caches(ctx, result)
        smart_before = _smart_temperature(ctx, target)
        try:
            self._run_matrix(ctx, result, fio, target, fio_tool.version or "unknown")
        finally:
            smart_after = _smart_temperature(ctx, target)
            if smart_before is not None or smart_after is not None:
                result.metadata["drive_temperature_c"] = {
                    "before": smart_before,
                    "after": smart_after,
                }
                if smart_after is not None and smart_after >= 70:
                    result.warnings.append(
                        f"drive temperature reached {smart_after:g} C; NVMe/SSD may throttle writes"
                    )
            if target.cleanup:
                try:
                    target.path.unlink(missing_ok=True)
                except OSError as exc:
                    result.warnings.append(
                        f"could not remove temporary test file {target.path}: {exc}"
                    )
        if target.fill_rate_mb_s is not None:
            result.metrics.append(
                make_metric(
                    key="disk.write.fill.mb_s",
                    name="Test-file fill throughput",
                    category="storage",
                    unit="MB/s",
                    direction="higher",
                    samples=[target.fill_rate_mb_s],
                    description="one-time preallocation/fill of the temporary test file (informational)",
                    source="builtin",
                    scored=False,
                    weight=0.0,
                    metadata={"size_bytes": target.region_bytes},
                )
            )
        if not result.metrics:
            result.status = "invalid"
        elif result.status != "partial":
            result.status = "ok"
        return result

    def _run_matrix(
        self,
        ctx: RunContext,
        result: BenchmarkResult,
        fio: str,
        target: StorageTarget,
        fio_version: str,
    ) -> None:
        sampler = Sampler(ctx, result)
        duration = ctx.duration("storage")
        workloads = _workloads(ctx, writable=target.writable)
        executed: list[dict[str, Any]] = []
        direct_mode = True
        for workload in workloads:
            specs = _specs_for(workload)
            if not specs:
                continue

            def sample(
                index: int, workload: Workload = workload, specs: list[MetricSpec] = specs
            ) -> Mapping[str, float]:
                nonlocal direct_mode
                warm = index < 0
                command = workload.command(fio, target, duration, warmup=warm)
                if not direct_mode and not workload.buffered:
                    command = [
                        arg.replace("--direct=1", "--direct=0")
                        if arg.startswith("--direct=")
                        else arg
                        for arg in command
                    ]
                started = time.perf_counter()
                outcome = ctx.runner.run(command, timeout=max(60.0, duration * 4 + 60))
                elapsed = time.perf_counter() - started
                # A filesystem may not support O_DIRECT. Retry once with
                # buffered I/O and clearly mark the run.
                if not outcome.ok and direct_mode and not workload.buffered:
                    direct_mode = False
                    result.warnings.append(
                        f"O_DIRECT failed for {workload.key}; storage metrics use buffered fio I/O "
                        "and are less directly comparable to the baseline"
                    )
                    command = [
                        arg.replace("--direct=1", "--direct=0")
                        if arg.startswith("--direct=")
                        else arg
                        for arg in command
                    ]
                    outcome = ctx.runner.run(command, timeout=max(60.0, duration * 4 + 60))
                if not outcome.ok:
                    detail = (
                        outcome.error or outcome.stderr.strip().splitlines()[-1]
                        if outcome.stderr.strip()
                        else "unknown error"
                    )
                    raise RuntimeError(f"fio {workload.key} failed: {detail}")
                payload = _find_json(outcome.stdout)
                stats = _job_stats(payload)
                values: dict[str, float] = {}
                prefix = f"disk.{workload.key}"
                if "read_mb_s" in stats and workload.direction == "read":
                    values[f"{prefix}.mb_s"] = float(stats["read_mb_s"] or 0.0)
                    values[f"{prefix}.iops"] = float(stats.get("read_iops") or 0.0)
                    for pct in ("50", "95", "99", "99_9"):
                        key = f"{prefix}.p{pct}_us"
                        if f"read_p{pct}_us" in stats:
                            values[key] = float(stats[f"read_p{pct}_us"] or 0.0)
                if "write_mb_s" in stats and workload.direction in {"write", "mixed"}:
                    values[f"{prefix}.mb_s"] = float(stats["write_mb_s"] or 0.0)
                    values[f"{prefix}.iops"] = float(stats.get("write_iops") or 0.0)
                    for pct in ("50", "95", "99", "99_9"):
                        key = f"{prefix}.p{pct}_us"
                        if f"write_p{pct}_us" in stats:
                            values[key] = float(stats[f"write_p{pct}_us"] or 0.0)
                for spec in specs:
                    if workload.rw in {"read", "write"} and spec.key.endswith(".iops"):
                        values.setdefault(
                            spec.key, float(stats.get(f"{workload.direction}_iops") or 0.0)
                        )
                if workload.rw == "randrw":
                    # Use aggregate IOPS for mixed workloads.
                    read_iops = float(stats.get("read_iops") or 0.0)
                    write_iops = float(stats.get("write_iops") or 0.0)
                    values[f"{prefix}.iops"] = read_iops + write_iops
                    values[f"{prefix}.mb_s"] = float(stats.get("read_mb_s") or 0.0) + float(
                        stats.get("write_mb_s") or 0.0
                    )
                executed.append(
                    {
                        "workload": workload.key,
                        "command": " ".join(command),
                        "elapsed_s": round(elapsed, 3),
                        "direct": "direct=1" in " ".join(command) and direct_mode,
                        "stats": {k: round(v, 4) for k, v in stats.items() if v is not None},
                    }
                )
                return values

            warmup = 1
            try:
                sampler.measure_multi(
                    sample,
                    specs,
                    warmup=warmup,
                    metadata={
                        "workload": workload.key,
                        "rw": workload.rw,
                        "block": workload.block,
                        "queue_depth": workload.qd,
                        "read_fraction": workload.read_fraction,
                        "target_type": target.kind,
                        "device_class": target.device_class,
                        "direct": workload.buffered is False and direct_mode,
                        "fio": fio_version,
                    },
                    duration_hint=workload.description,
                )
            except Exception as exc:
                result.warnings.append(f"workload {workload.key} skipped: {exc}")
        result.metadata["workloads"] = executed
        result.metadata["direct_io"] = direct_mode
        requested = len(workloads)
        if len(executed) < requested:
            result.metadata["workloads_failed"] = requested - len(executed)
            result.status = "partial"


def _drop_caches(ctx: RunContext, result: BenchmarkResult) -> None:
    try:
        sync = getattr(os, "sync", None)
        if sync is not None:
            sync()
        Path("/proc/sys/vm/drop_caches").write_text("3\n", encoding="utf-8")
        result.metadata["caches_dropped"] = True
    except OSError as exc:
        result.warnings.append(f"could not drop caches (requires root): {exc}")


def _storage_supported() -> bool:
    return os.name == "posix"


def _smart_temperature(ctx: RunContext, target: StorageTarget) -> float | None:
    if target.device_name is None:
        return None
    tool = ctx.environment.tool("smartctl")
    if tool is None or not tool.available:
        return None
    outcome = ctx.runner.run(
        [tool.path or "smartctl", "-A", "-j", f"/dev/{target.device_name}"], timeout=15
    )
    if not outcome.ok or not outcome.stdout.strip():
        return None
    try:
        payload = json.loads(outcome.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    temperature = payload.get("temperature")
    if isinstance(temperature, dict) and isinstance(temperature.get("current"), int | float):
        return float(temperature["current"])
    nvme = payload.get("nvme_smart_health_information_log")
    if isinstance(nvme, dict) and isinstance(nvme.get("temperature"), int | float):
        return float(nvme["temperature"])
    return None
