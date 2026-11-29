"""CPU benchmarks with reproducible built-in workloads.

The scored engine is dependency-free and deliberately standardized:

* single-thread SHA-256 throughput (OpenSSL via hashlib, hardware accelerated)
* 16-process aggregate SHA-256 throughput (scaling and memory subsystem)
* single-thread zlib compression (integer-heavy real-world-style work)
* single-thread prime sieve (branch and integer throughput, CPython workload)

External tools add corroborating evidence but never alter a score unless a
baseline explicitly targets their metric.
"""

from __future__ import annotations

import contextlib
import hashlib
import multiprocessing
import os
import sys
import time
import zlib
from concurrent.futures import ProcessPoolExecutor

from svbench.benchmarks.base import Benchmark, MetricSpec, PlanItem, Sampler
from svbench.benchmarks.context import RunContext
from svbench.models import BenchmarkResult, make_metric
from svbench.utils.proc import first_line

_SHA_BUFFER_MIB = 16
_ZLIB_BUFFER_MIB = 8
_PRIME_LIMIT = 2_000_000
_MAX_SCORED_WORKERS = 16
# Linux 6.6+ defaults to fork; explicit spawn selection would add startup cost.
# Spawn is slower to start but avoids forking a process that has a live thermal
# sampler thread.  Worker startup is outside the measured interval.
_MP_CONTEXT = multiprocessing.get_context("spawn")


def _corpus(size: int, *, compressible: bool) -> bytes:
    if compressible:
        line = b'{"host":"svbench","metric":"cpu","value":1234567,"note":"reproducible workload"}\n'
        repeats = (size // len(line)) + 1
        return (line * repeats)[:size]
    pattern = bytes(range(256))
    return (pattern * ((size // len(pattern)) + 1))[:size]


def _hash_until(seconds: float, data: bytes) -> float:
    deadline = time.perf_counter() + seconds
    total = 0
    while True:
        hashlib.sha256(data).digest()
        total += len(data)
        if time.perf_counter() >= deadline:
            break
    return total


def _zlib_until(seconds: float, data: bytes) -> float:
    deadline = time.perf_counter() + seconds
    total = 0
    while True:
        zlib.compress(data, 6)
        total += len(data)
        if time.perf_counter() >= deadline:
            break
    return total


def _sieve(limit: int) -> int:
    flags = bytearray(b"\x01") * (limit + 1)
    flags[0] = flags[1] = 0
    for candidate in range(2, int(limit**0.5) + 1):
        if flags[candidate]:
            flags[candidate * candidate : limit + 1 : candidate] = b"\x00" * (
                (limit - candidate * candidate) // candidate + 1
            )
    return sum(flags)


def _prime_until(seconds: float) -> float:
    deadline = time.perf_counter() + seconds
    total = 0
    while True:
        _sieve(_PRIME_LIMIT)
        total += _PRIME_LIMIT
        if time.perf_counter() >= deadline:
            break
    return total


def _pin_worker(cpu: int) -> None:
    if hasattr(os, "sched_setaffinity"):
        with contextlib.suppress(OSError):
            os.sched_setaffinity(0, {cpu})


def _hash_worker(payload: tuple[float, int, int]) -> int:
    seconds, size, cpu = payload
    _pin_worker(cpu)
    data = _corpus(size, compressible=False)
    deadline = time.perf_counter() + seconds
    total = 0
    while time.perf_counter() < deadline:
        hashlib.sha256(data).digest()
        total += len(data)
    return total


def _single_cpu(ctx: RunContext) -> int | None:
    return ctx.pick_cpu()


class CPUBenchmark(Benchmark):
    id = "cpu.builtin"
    category = "cpu"
    name = "CPU synthetic suite"
    description = "SHA-256, zlib compression, prime sieve, single and multi-thread"

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        minutes = (ctx.runs * 4 * ctx.duration("cpu") * 1.15) / 60
        workers = min(_MAX_SCORED_WORKERS, ctx.worker_count())
        return [
            PlanItem(
                description=(
                    f"single-thread SHA-256, zlib-6 compression and prime sieve for "
                    f"{ctx.runs} runs of ~{ctx.duration('cpu'):g}s each"
                ),
                builtin=True,
                notes=["affinity: one allowed CPU", f"estimated CPU time: {minutes:.1f} min"],
            ),
            PlanItem(
                description=f"aggregate SHA-256 with {workers} worker processes",
                builtin=True,
                notes=[
                    "measures multi-core scaling and memory bandwidth",
                    "worker count fixed for baseline comparability",
                ],
            ),
        ]

    def run(self, ctx: RunContext) -> BenchmarkResult:
        result = self.new_result()
        workers = min(_MAX_SCORED_WORKERS, ctx.worker_count())
        result.metadata.update(
            {
                "sha_buffer_mib": _SHA_BUFFER_MIB,
                "zlib_buffer_mib": _ZLIB_BUFFER_MIB,
                "zlib_level": 6,
                "prime_limit": _PRIME_LIMIT,
                "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                "process_workers": workers,
                "scored_workers_target": _MAX_SCORED_WORKERS,
            }
        )
        sampler = Sampler(ctx, result)
        sha_data = _corpus(_SHA_BUFFER_MIB * 1024 * 1024, compressible=False)
        zlib_data = _corpus(_ZLIB_BUFFER_MIB * 1024 * 1024, compressible=True)
        result.metadata["corpus_sha256"] = hashlib.sha256(sha_data).hexdigest()[:16]
        result.metadata["zlib_corpus_sha256"] = hashlib.sha256(zlib_data).hexdigest()[:16]

        duration = ctx.duration("cpu")
        cpu = _single_cpu(ctx)

        def sha_single_rate(index: int) -> float:
            target = duration if index >= 0 else min(0.4, duration)
            started = time.perf_counter()
            total = _hash_until(target, sha_data)
            elapsed = time.perf_counter() - started
            return total / (2**20) / elapsed

        def zlib_rate(index: int) -> float:
            target = duration if index >= 0 else min(0.4, duration)
            started = time.perf_counter()
            total = _zlib_until(target, zlib_data)
            elapsed = time.perf_counter() - started
            return total / (2**20) / elapsed

        def prime_rate(index: int) -> float:
            target = duration if index >= 0 else min(0.4, duration)
            started = time.perf_counter()
            total = _prime_until(target)
            elapsed = time.perf_counter() - started
            return total / 1_000_000 / elapsed

        metadata = {
            "affinity_cpu": cpu,
            "duration_target_s": duration,
            "method": "svbench-cpu-1",
        }
        with ctx.pinned_to(cpu):
            sampler.measure(
                sha_single_rate,
                MetricSpec(
                    key="cpu.single.sha256_mb_s",
                    name="Single-thread SHA-256",
                    unit="MiB/s",
                    direction="higher",
                    description="SHA-256 over a 16 MiB buffer, OpenSSL implementation through hashlib",
                    weight=0.35,
                    min_value=1.0,
                    max_value=100_000.0,
                ),
                metadata=metadata,
            )
            sampler.measure(
                zlib_rate,
                MetricSpec(
                    key="cpu.single.zlib_mb_s",
                    name="Single-thread zlib compression",
                    unit="MiB/s",
                    direction="higher",
                    description="zlib level 6 over an 8 MiB compressible JSON-like corpus",
                    weight=0.15,
                    min_value=0.1,
                    max_value=20_000.0,
                ),
                metadata={**metadata, "compression_level": 6},
            )
            sampler.measure(
                prime_rate,
                MetricSpec(
                    key="cpu.single.prime_sieve_mops_s",
                    name="Prime sieve",
                    unit="Mops/s",
                    direction="higher",
                    description="Eratosthenes sieve below 2,000,000 in CPython; integer/branch throughput",
                    weight=0.15,
                    min_value=0.001,
                    max_value=10_000.0,
                ),
                metadata={**metadata, "interpreter": "CPython"},
            )

        if workers >= 2:
            self._run_multi(ctx, result, sampler, workers)
        else:
            result.warnings.append("multi-thread SHA-256 skipped: fewer than two usable CPUs")

        self._maybe_sysbench(ctx, result)
        result.status = "ok" if result.metrics else "invalid"
        return result

    def _run_multi(
        self, ctx: RunContext, result: BenchmarkResult, sampler: Sampler, workers: int
    ) -> None:
        cpus = ctx.available_cpus()[:workers]
        if not cpus:
            cpus = list(range(workers))
        pool = ProcessPoolExecutor(max_workers=workers, mp_context=_MP_CONTEXT)

        def batch(seconds: float) -> float:
            started = time.perf_counter()
            futures = [
                pool.submit(
                    _hash_worker,
                    (seconds, _SHA_BUFFER_MIB * 1024 * 1024, cpus[index % len(cpus)]),
                )
                for index in range(workers)
            ]
            total = sum(future.result() for future in futures)
            elapsed = time.perf_counter() - started
            return total / (2**20) / elapsed

        duration = ctx.duration("cpu")
        metadata = {
            "workers": workers,
            "scored_workers_target": _MAX_SCORED_WORKERS,
            "per_worker_buffer_mib": _SHA_BUFFER_MIB,
            "method": "svbench-cpu-multi-sha256-1",
            "affinity": "round-robin across allowed CPUs",
        }
        try:
            batch(min(0.4, duration / 2))
            sampler.measure(
                lambda index: batch(duration if index >= 0 else min(0.4, duration)),
                MetricSpec(
                    key="cpu.multi.sha256_mb_s",
                    name="Multi-process SHA-256",
                    unit="MiB/s",
                    direction="higher",
                    description=(
                        f"aggregate SHA-256 throughput from {workers} worker processes "
                        "(fixed concurrency for baseline comparability)"
                    ),
                    weight=0.35,
                    min_value=1.0,
                    max_value=1_000_000.0,
                ),
                metadata=metadata,
                duration_hint=f"{workers} workers",
            )
        except Exception as exc:
            result.warnings.append(f"multi-thread SHA-256 failed: {type(exc).__name__}: {exc}")
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def _maybe_sysbench(self, ctx: RunContext, result: BenchmarkResult) -> None:
        tool = ctx.environment.tool("sysbench")
        if tool is None or not tool.available:
            return
        runs = max(1, min(3, ctx.runs))
        samples: list[float] = []
        prefix = ctx.taskset_prefix(ctx.pick_cpu())
        seconds = max(1, int(min(ctx.duration("cpu"), 10)))
        command = [
            tool.path or "sysbench",
            "cpu",
            "--cpu-max-prime=20000",
            "--threads=1",
            f"--time={seconds}",
            "run",
        ]
        for _ in range(runs):
            outcome = ctx.runner.run(prefix + command, timeout=max(20, ctx.duration("cpu") * 3))
            if not outcome.ok:
                result.warnings.append(
                    f"sysbench CPU run failed: {first_line(outcome.stderr) or outcome.error}"
                )
                return
            for line in outcome.stdout.splitlines():
                if "events per second" in line and ":" in line:
                    with contextlib.suppress(ValueError):
                        samples.append(float(line.split(":", 1)[1].strip()))
        if samples:
            result.metrics.append(
                make_metric(
                    key="cpu.sysbench.events_s",
                    name="sysbench CPU events/s",
                    category="cpu",
                    unit="events/s",
                    direction="higher",
                    samples=samples,
                    description="sysbench cpu --cpu-max-prime=20000, one thread (corroboration only)",
                    source="sysbench",
                    weight=0.0,
                    scored=False,
                    metadata={
                        "command": " ".join(prefix + command),
                        "tool": tool.version,
                        "note": "unscored unless a baseline explicitly provides this metric",
                    },
                )
            )


class CPUScalingBenchmark(Benchmark):
    id = "cpu.scaling"
    category = "cpu"
    name = "CPU scalability"
    description = "Aggregate SHA-256 throughput across all usable CPUs (deep profiles)"

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        if ctx.config.profile != "deep":
            return False, "scalability sweep is only run in the deep profile"
        if ctx.worker_count() < 4:
            return False, "fewer than four usable CPUs"
        return True, ""

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        workers = ctx.worker_count(cap=64)
        return [
            PlanItem(
                description=f"aggregate SHA-256 with {workers} processes to measure scaling efficiency",
                builtin=True,
            )
        ]

    def run(self, ctx: RunContext) -> BenchmarkResult:
        result = self.new_result()
        workers = ctx.worker_count(cap=64)
        cpus = ctx.available_cpus()[:workers]
        samples: list[tuple[int, float]] = []
        pool = ProcessPoolExecutor(max_workers=workers, mp_context=_MP_CONTEXT)
        duration = min(ctx.duration("cpu"), 2.0)

        def batch(n: int) -> float:
            started = time.perf_counter()
            futures = [
                pool.submit(
                    _hash_worker,
                    (duration, _SHA_BUFFER_MIB * 1024 * 1024, cpus[index % max(1, len(cpus))]),
                )
                for index in range(n)
            ]
            total = sum(f.result() for f in futures)
            return total / (2**20) / (time.perf_counter() - started)

        try:
            for count in sorted({1, max(1, workers // 4), max(2, workers // 2), workers}):
                samples.append((count, batch(count)))
            max_count, max_throughput = samples[-1]
            result.metrics.append(
                make_metric(
                    key="cpu.scaling.sha256_mb_s",
                    name="All-worker SHA-256 throughput",
                    category="cpu",
                    unit="MiB/s",
                    direction="higher",
                    samples=[max_throughput],
                    description=f"aggregate throughput at {max_count} workers",
                    scored=False,
                    weight=0.0,
                    metadata={
                        "thread_counts": [c for c, _ in samples],
                        "throughput_by_worker_count": [v for _, v in samples],
                        "duration_s": duration,
                    },
                )
            )
            if len(samples) >= 2 and samples[0][1] > 0:
                scaling = samples[-1][1] / samples[0][1]
                result.metrics.append(
                    make_metric(
                        key="cpu.scaling.efficiency",
                        name="Thread scaling efficiency",
                        category="cpu",
                        unit="x",
                        direction="higher",
                        samples=[scaling],
                        description="aggregate maximum-core throughput divided by one-worker throughput",
                        scored=False,
                        weight=0.0,
                        metadata={
                            "thread_counts": [c for c, _ in samples],
                            "single_worker_mb_s": samples[0][1],
                        },
                    )
                )
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        result.status = "ok" if result.metrics else "invalid"
        return result
