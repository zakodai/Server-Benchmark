"""Memory bandwidth/latency benchmarks.

Portable measurements use libc ``memmove`` through ctypes (real memory traffic,
GIL released).  Optional native measurements add dependent-load latency and a
STREAM triad.  Every scored metric has a documented workload size; per-worker
metrics record concurrency so the scorer can normalize against the baseline.
"""

from __future__ import annotations

import ctypes
import gc
import mmap
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress

from svbench.benchmarks.base import Benchmark, MetricSpec, PlanItem, Sampler
from svbench.benchmarks.context import RunContext
from svbench.benchmarks.native import (
    NativeEngineInfo,
    compiler_available,
    ensure_engine,
    run_engine,
)
from svbench.logging_utils import get_logger
from svbench.models import BenchmarkResult, make_metric

_LOG = get_logger(__name__)

_SINGLE_MIB = 256
_MULTI_MIB_PER_WORKER = 16
_MULTI_WORKERS_TARGET = 16
_MIB = 1024 * 1024


def _available_gib(ctx: RunContext) -> float | None:
    return ctx.hardware.memory.available_gib or ctx.hardware.memory.total_gib


def _single_mib(ctx: RunContext) -> int:
    available = _available_gib(ctx)
    if available is not None and available < 3:
        return 64
    return _SINGLE_MIB


def _worker_mib(ctx: RunContext) -> int:
    available = _available_gib(ctx)
    if available is not None and available < 2:
        return 4
    return _MULTI_MIB_PER_WORKER


@contextmanager
def _buffers(size: int) -> Iterator[tuple[int, int]]:
    src = mmap.mmap(-1, size)
    dst = mmap.mmap(-1, size)
    try:
        src_view = ctypes.c_char.from_buffer(src)
        dst_view = ctypes.c_char.from_buffer(dst)
        src_addr = ctypes.addressof(src_view)
        dst_addr = ctypes.addressof(dst_view)
        ctypes.memset(src_addr, 0xA5, size)
        ctypes.memset(dst_addr, 0x5A, size)
        yield src_addr, dst_addr
    finally:
        # ctypes buffers export pointers into the mmap; drop them before close.
        with suppress(UnboundLocalError):
            del src_view, dst_view
        gc.collect()
        for mapping in (src, dst):
            try:
                mapping.close()
            except BufferError:
                # Defensive fallback: never leak this into the benchmark result.
                pass


def _pin_thread(cpu: int) -> None:
    if hasattr(os, "sched_setaffinity"):
        with suppress(OSError):
            os.sched_setaffinity(0, {cpu})


def _thread_copy(
    cpu: int,
    size: int,
    seconds: float,
    ready: threading.Barrier,
    start: threading.Event,
    output: list[int],
    index: int,
    errors: list[str],
) -> None:
    try:
        _pin_thread(cpu)
        with _buffers(size) as (src_addr, dst_addr):
            ready.wait(timeout=30)
            start.wait(timeout=30)
            deadline = time.perf_counter() + seconds
            total = 0
            while time.perf_counter() < deadline:
                ctypes.memmove(dst_addr, src_addr, size)
                total += size
            output[index] = total
    except BaseException as exc:
        import traceback

        errors.append(f"{type(exc).__name__}: {exc} :: {traceback.format_exc()[-800:]}")
        with suppress(Exception):
            ready.abort()


class MemoryBenchmark(Benchmark):
    id = "memory.builtin"
    category = "memory"
    name = "Memory bandwidth and latency"
    description = (
        "memmove copy bandwidth, aggregate copy, native pointer-chase latency and STREAM triad"
    )

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        items = [
            PlanItem(
                description=f"single-thread memmove copy of a {_single_mib(ctx)} MiB buffer",
                builtin=True,
            ),
            PlanItem(
                description=(
                    f"aggregate copy with {min(_MULTI_WORKERS_TARGET, ctx.worker_count())} threads "
                    f"({_worker_mib(ctx)} MiB per thread)"
                ),
                builtin=True,
            ),
        ]
        if compiler_available(ctx):
            items.append(
                PlanItem(
                    description="native dependent-load pointer chase and STREAM triad",
                    builtin=True,
                    notes=["compiled on demand from bundled C source"],
                )
            )
        else:
            items.append(
                PlanItem(
                    description="native latency/STREAM probes skipped",
                    builtin=True,
                    notes=["no C compiler (cc/gcc/clang) found"],
                )
            )
        return items

    def run(self, ctx: RunContext) -> BenchmarkResult:
        result = self.new_result()
        sampler = Sampler(ctx, result)
        duration = ctx.duration("memory")
        single_mib = _single_mib(ctx)
        workers = min(_MULTI_WORKERS_TARGET, ctx.worker_count())
        worker_mib = _worker_mib(ctx)
        result.metadata.update(
            {
                "single_buffer_mib": single_mib,
                "worker_buffer_mib": worker_mib,
                "workers": workers,
                "workers_target": _MULTI_WORKERS_TARGET,
                "method": "svbench-memory-1",
                "copy_semantics": "bytes copied per second (source bytes); memmove counts one read and one write",
            }
        )
        cpu = ctx.pick_cpu()
        with _buffers(single_mib * _MIB) as (src_addr, dst_addr):
            ctypes.memmove(dst_addr, src_addr, 4096)
            if ctypes.string_at(src_addr, 16) != ctypes.string_at(dst_addr, 16):
                result.errors.append("copy verification failed during setup")
            with ctx.pinned_to(cpu):

                def copy_rate(index: int) -> float:
                    target = duration if index >= 0 else min(0.4, duration)
                    started = time.perf_counter()
                    deadline = started + target
                    total = 0
                    while time.perf_counter() < deadline:
                        ctypes.memmove(dst_addr, src_addr, single_mib * _MIB)
                        total += single_mib * _MIB
                    elapsed = time.perf_counter() - started
                    return total / _MIB / elapsed

                sampler.measure(
                    copy_rate,
                    MetricSpec(
                        key="mem.copy_mb_s",
                        name="Single-thread memory copy",
                        unit="MiB/s",
                        direction="higher",
                        description=f"libc memmove of a {single_mib} MiB buffer, one thread",
                        weight=0.25,
                        min_value=10.0,
                        max_value=2_000_000.0,
                    ),
                    metadata={
                        "buffer_mib": single_mib,
                        "affinity_cpu": cpu,
                        "copy_semantics": "source bytes; one read + one write",
                    },
                )

        if workers >= 2:
            self._measure_multi(ctx, result, sampler, workers, worker_mib, duration)
        else:
            result.warnings.append("aggregate memory copy skipped: fewer than two usable CPUs")

        engine = ensure_engine(ctx)
        if engine.available:
            self._measure_native(ctx, result, sampler, engine, duration)
        else:
            result.warnings.append(
                f"native latency/STREAM metrics skipped ({engine.error or 'compiler unavailable'}); "
                "memory score uses copy bandwidth only"
            )

        self._measure_allocation(ctx, result, sampler, duration)
        if ctx.config.profile == "deep" and len(ctx.hardware.memory.numa) > 1:
            self._measure_numa(ctx, result, duration)
        result.status = "ok" if result.metrics else "invalid"
        return result

    def _measure_multi(
        self,
        ctx: RunContext,
        result: BenchmarkResult,
        sampler: Sampler,
        workers: int,
        worker_mib: int,
        duration: float,
    ) -> None:
        cpus = ctx.available_cpus()[:workers]
        if not cpus:
            cpus = list(range(workers))
        size = worker_mib * _MIB

        def batch(seconds: float) -> float:
            ready = threading.Barrier(workers + 1)
            start = threading.Event()
            output = [0] * workers
            errors: list[str] = []
            threads = [
                threading.Thread(
                    target=_thread_copy,
                    args=(cpus[i % len(cpus)], size, seconds, ready, start, output, i, errors),
                    name=f"svbench-mem-{i}",
                    daemon=True,
                )
                for i in range(workers)
            ]
            for thread in threads:
                thread.start()
            try:
                ready.wait(timeout=60)
            except threading.BrokenBarrierError as exc:
                for thread in threads:
                    thread.join(timeout=5)
                raise RuntimeError(
                    f"memory workers failed during setup: {'; '.join(errors[:2])}"
                ) from exc
            started = time.perf_counter()
            start.set()
            for thread in threads:
                thread.join(timeout=seconds + 30)
            elapsed = time.perf_counter() - started
            if errors:
                raise RuntimeError(errors[0])
            if any(thread.is_alive() for thread in threads):
                raise RuntimeError("memory worker did not stop")
            return sum(output) / _MIB / elapsed

        sampler.measure(
            lambda index: batch(duration if index >= 0 else min(0.4, duration)),
            MetricSpec(
                key="mem.copy_multi_mb_s",
                name="Aggregate memory copy",
                unit="MiB/s",
                direction="higher",
                description=(
                    f"aggregate libc memmove across {workers} threads with independent "
                    f"{worker_mib} MiB buffers"
                ),
                weight=0.30,
                min_value=10.0,
                max_value=5_000_000.0,
            ),
            metadata={
                "workers": workers,
                "workers_target": _MULTI_WORKERS_TARGET,
                "per_worker_mib": worker_mib,
                "affinity": "one CPU per worker",
                "copy_semantics": "source bytes; one read + one write",
            },
        )

    def _measure_native(
        self,
        ctx: RunContext,
        result: BenchmarkResult,
        sampler: Sampler,
        engine: NativeEngineInfo,
        duration: float,
    ) -> None:
        available = _available_gib(ctx)
        chase_size = 256 if available is None or available >= 2 else 64
        steps = max(2_000_000, min(80_000_000, int(min(duration, 4.0) * 10_000_000)))

        def latency(index: int) -> float:
            payload = run_engine(
                ctx,
                engine,
                "chase",
                "--size-mb",
                str(chase_size),
                "--steps",
                str(steps if index >= 0 else max(500_000, steps // 6)),
                timeout=max(30.0, duration * 3),
            )
            return float(payload["value"])

        sampler.measure(
            latency,
            MetricSpec(
                key="mem.latency_ns",
                name="Dependent-load memory latency",
                unit="ns",
                direction="lower",
                description=f"random pointer chase over a {chase_size} MiB working set; per access",
                weight=0.30,
                min_value=1.0,
                max_value=5000.0,
            ),
            metadata={
                "working_set_mib": chase_size,
                "steps": steps,
                "engine": engine.compiler,
                "engine_source_sha256": engine.source_sha256,
            },
        )

        stream_size = 256 if available is None or available >= 3 else 64
        loops = max(1, min(500, int((min(duration, 4.0) * 20 * 1024) / (3 * stream_size))))

        def triad(index: int) -> float:
            payload = run_engine(
                ctx,
                engine,
                "stream",
                "--size-mb",
                str(stream_size),
                "--loops",
                str(loops if index >= 0 else max(1, loops // 6)),
                timeout=max(30.0, duration * 3),
            )
            return float(payload["value"])

        sampler.measure(
            triad,
            MetricSpec(
                key="mem.stream_triad_mb_s",
                name="STREAM triad bandwidth",
                unit="MiB/s",
                direction="higher",
                description="single-thread c[i]=a[i]+scalar*b[i] over 256 MiB arrays; 3x traffic counted",
                weight=0.15,
                min_value=10.0,
                max_value=2_000_000.0,
            ),
            metadata={
                "working_set_mib": stream_size * 3,
                "loops": loops,
                "engine": engine.compiler,
                "engine_source_sha256": engine.source_sha256,
            },
        )

    def _measure_allocation(
        self, ctx: RunContext, result: BenchmarkResult, sampler: Sampler, duration: float
    ) -> None:
        def allocation(index: int) -> float:
            target = min(duration, 1.5) if index >= 0 else 0.2
            deadline = time.perf_counter() + target
            total = 0
            while time.perf_counter() < deadline:
                buffer = bytearray(_MIB)
                buffer[0] = 1
                total += _MIB
                del buffer
            return total / _MIB / (time.perf_counter() - (deadline - target))

        sampler.measure(
            allocation,
            MetricSpec(
                key="mem.alloc_mb_s",
                name="Small-buffer allocation throughput",
                unit="MiB/s",
                direction="higher",
                description="1 MiB bytearray allocate/touch/free; allocator and page-fault behaviour",
                weight=0.0,
                scored=False,
                min_value=0.1,
                max_value=10_000_000.0,
            ),
        )

    def _measure_numa(self, ctx: RunContext, result: BenchmarkResult, duration: float) -> None:
        size_mib = 64
        for node in ctx.hardware.memory.numa:
            cpu = _first_cpu(node.cpus)
            if cpu is None:
                continue
            with _buffers(size_mib * _MIB) as (src_addr, dst_addr), ctx.pinned_to(cpu):
                started = time.perf_counter()
                total = 0
                while time.perf_counter() - started < min(duration, 0.75):
                    ctypes.memmove(dst_addr, src_addr, size_mib * _MIB)
                    total += size_mib * _MIB
                elapsed = time.perf_counter() - started
            result.metrics.append(
                make_metric(
                    key=f"mem.numa.{node.node_id}.copy_mb_s",
                    name=f"NUMA node {node.node_id} copy bandwidth",
                    category="memory",
                    unit="MiB/s",
                    direction="higher",
                    samples=[total / _MIB / elapsed],
                    description=f"single-thread copy pinned to node {node.node_id}",
                    scored=False,
                    weight=0.0,
                    metadata={
                        "node": node.node_id,
                        "cpu": cpu,
                        "buffer_mib": size_mib,
                        "samples": 1,
                    },
                )
            )


def _first_cpu(cpulist: str) -> int | None:
    if not cpulist:
        return None
    first = cpulist.split(",")[0]
    if "-" in first:
        try:
            return int(first.split("-", 1)[0])
        except ValueError:
            return None
    try:
        return int(first)
    except ValueError:
        return None
