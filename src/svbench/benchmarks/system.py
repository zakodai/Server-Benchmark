"""System microbenchmarks and measured efficiency signals.

These workloads are informational: the 10% system/efficiency sub-score is a
documented compliance rubric over measured governor, turbo, background load,
CPU steal and memory headroom (see docs/scoring.md).  No synthetic points.
"""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import time
from pathlib import Path

from svbench.benchmarks.base import Benchmark, MetricSpec, PlanItem, Sampler, SkippedBenchmark
from svbench.benchmarks.context import RunContext
from svbench.models import BenchmarkResult, make_metric

_MIB = 1024 * 1024


def _ctxt_count(fs: object) -> int | None:
    text = fs.read_text("/proc/stat") or ""  # type: ignore[attr-defined]
    for line in text.splitlines():
        if line.startswith("ctxt "):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def _steal_snapshot(fs: object) -> tuple[int, int] | None:
    text = fs.read_text("/proc/stat") or ""  # type: ignore[attr-defined]
    for line in text.splitlines():
        if line.startswith("cpu "):
            values = [int(v) for v in line.split()[1:9] if v.isdigit()]
            if len(values) >= 8:
                total = sum(values)
                steal = values[7]
                return total, steal
            return None
    return None


class SystemBenchmark(Benchmark):
    id = "system.builtin"
    category = "system"
    name = "System call and process benchmarks"
    description = "fork rate, pipe/socket throughput, file creation, pipe ping-pong"

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        if os.name != "posix":
            return False, "system microbenchmarks require Linux/POSIX"
        return True, ""

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        return [
            PlanItem(
                description=f"fork rate, pipe and Unix-socket throughput, file creation, context-switch ping-pong "
                f"({ctx.runs} samples)",
                builtin=True,
            )
        ]

    def run(self, ctx: RunContext) -> BenchmarkResult:
        if os.name != "posix":
            raise SkippedBenchmark("system microbenchmarks require Linux/POSIX")
        result = self.new_result()
        sampler = Sampler(ctx, result)
        duration = ctx.duration("system")
        steal_before = _steal_snapshot(ctx.fs)
        ctxt_before = _ctxt_count(ctx.fs)
        started = time.monotonic()
        samples = min(ctx.runs, 5)

        sampler.measure(
            lambda index: self._fork_rate(min(duration, 1.0) if index >= 0 else 0.25),
            MetricSpec(
                key="sys.fork.rate_s",
                name="Process fork rate",
                unit="forks/s",
                direction="higher",
                description="fork+wait of short-lived processes; sequential, single thread",
                weight=0.0,
                scored=False,
                min_value=0.1,
                max_value=1_000_000.0,
            ),
            runs=samples,
        )
        sampler.measure(
            lambda index: self._pipe_rate(min(duration, 1.5) if index >= 0 else 0.2),
            MetricSpec(
                key="sys.pipe.gbps",
                name="Pipe throughput",
                unit="GB/s",
                direction="higher",
                description="write/read through a 64 KiB chunked OS pipe, one reader thread",
                weight=0.0,
                scored=False,
                min_value=0.001,
                max_value=1000.0,
            ),
            runs=samples,
        )
        sampler.measure(
            lambda index: self._socket_rate(min(duration, 1.5) if index >= 0 else 0.2),
            MetricSpec(
                key="sys.unix_socket.gbps",
                name="Unix socket throughput",
                unit="GB/s",
                direction="higher",
                description="streaming sendall/recv over an AF_UNIX socketpair",
                weight=0.0,
                scored=False,
                min_value=0.001,
                max_value=1000.0,
            ),
            runs=samples,
        )
        sampler.measure(
            lambda index: self._file_create_rate(ctx.run_dir("system-files"), 400),
            MetricSpec(
                key="sys.file_create.ops_s",
                name="File creation rate",
                unit="ops/s",
                direction="higher",
                description="create+unlink empty files in the run work directory (metadata-heavy)",
                weight=0.0,
                scored=False,
                min_value=0.1,
                max_value=1_000_000.0,
            ),
            runs=samples,
            metadata={"directory": str(ctx.workdir)},
        )
        self._context_switch(ctx, result, min(duration, 1.0))
        self._epoll(ctx, result, min(duration, 1.0))
        steal_after = _steal_snapshot(ctx.fs)
        ctxt_after = _ctxt_count(ctx.fs)
        elapsed = max(0.001, time.monotonic() - started)
        if ctxt_before is not None and ctxt_after is not None:
            context_rate = (ctxt_after - ctxt_before) / elapsed
            result.metadata["context_switches_per_s"] = round(context_rate, 1)
            result.metrics.append(
                make_metric(
                    key="sys.context_switches_s",
                    name="Context switch rate during system probes",
                    category="system",
                    unit="switches/s",
                    direction="higher",
                    samples=[round(context_rate, 1)],
                    description="kernel context switches over the system-probe window",
                    scored=False,
                    weight=0.0,
                    metadata={"source": "/proc/stat ctxt"},
                )
            )
        if steal_before and steal_after:
            total_delta = steal_after[0] - steal_before[0]
            steal_delta = steal_after[1] - steal_before[1]
            if total_delta > 0:
                steal_pct = 100.0 * steal_delta / total_delta
                result.metadata["cpu_steal_pct"] = round(steal_pct, 3)
                result.metrics.append(
                    make_metric(
                        key="sys.cpu_steal_pct",
                        name="CPU steal time",
                        category="system",
                        unit="%",
                        direction="lower",
                        samples=[steal_pct],
                        description="hypervisor steal time measured over the system benchmark window",
                        scored=False,
                        weight=0.0,
                        metadata={"source": "/proc/stat"},
                    )
                )
        result.status = "ok" if result.metrics else "invalid"
        return result

    @staticmethod
    def _fork_rate(seconds: float) -> float:
        deadline = time.perf_counter() + seconds
        count = 0
        fork = os.fork  # type: ignore[attr-defined]
        while time.perf_counter() < deadline:
            pid = fork()
            if pid == 0:
                os._exit(0)
            os.waitpid(pid, 0)
            count += 1
        return count / seconds

    @staticmethod
    def _pipe_rate(seconds: float) -> float:
        read_fd, write_fd = os.pipe()
        total = 128 * _MIB
        received = [0]
        chunk = b"\x00" * (64 * 1024)

        def reader() -> None:
            try:
                while received[0] < total:
                    data = os.read(read_fd, 64 * 1024)
                    if not data:
                        break
                    received[0] += len(data)
            finally:
                os.close(read_fd)

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        started = time.perf_counter()
        sent = 0
        try:
            while sent < total and time.perf_counter() - started < seconds:
                sent += os.write(write_fd, chunk)
        finally:
            os.close(write_fd)
        thread.join(timeout=max(5, seconds * 2))
        elapsed = time.perf_counter() - started
        return received[0] / 1e9 / elapsed if elapsed > 0 else 0.0

    @staticmethod
    def _socket_rate(seconds: float) -> float:
        left, right = socket.socketpair()
        total = 128 * _MIB
        received = [0]
        chunk = b"\x00" * (64 * 1024)

        def reader() -> None:
            try:
                while received[0] < total:
                    data = right.recv(256 * 1024)
                    if not data:
                        break
                    received[0] += len(data)
            finally:
                right.close()

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        started = time.perf_counter()
        sent = 0
        try:
            while sent < total and time.perf_counter() - started < seconds:
                left.sendall(chunk)
                sent += len(chunk)
        finally:
            left.close()
        thread.join(timeout=max(5, seconds * 2))
        elapsed = time.perf_counter() - started
        return received[0] / 1e9 / elapsed if elapsed > 0 else 0.0

    @staticmethod
    def _file_create_rate(parent: Path, count: int) -> float:
        directory = parent / f"files-{os.getpid()}-{time.monotonic_ns()}"
        directory.mkdir(parents=True, exist_ok=False)
        base = os.getpid()
        started = time.perf_counter()
        paths: list[str] = []
        try:
            for index in range(count):
                path = directory / f"f-{base}-{index}"
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(descriptor)
                paths.append(str(path))
        finally:
            for file_path in paths:
                with contextlib.suppress(OSError):
                    os.unlink(file_path)
            with contextlib.suppress(OSError):
                directory.rmdir()
        elapsed = time.perf_counter() - started
        return count / elapsed if elapsed > 0 else 0.0

    @staticmethod
    def _epoll(ctx: RunContext, result: BenchmarkResult, seconds: float) -> None:
        try:
            import select
        except ImportError:
            return
        epoll_factory = getattr(select, "epoll", None)
        if epoll_factory is None:
            return
        left, right = socket.socketpair()
        epoll = epoll_factory()
        events = 0
        try:
            epoll.register(left.fileno(), getattr(select, "EPOLLIN", 1))
            started = time.perf_counter()
            payload = b"x" * 4096
            right.sendall(payload)
            while time.perf_counter() - started < seconds:
                if not epoll.poll(0.1):
                    right.sendall(payload)
                    continue
                if left.recv(4096):
                    events += 1
                    right.sendall(payload)
            elapsed = max(1e-9, time.perf_counter() - started)
            result.metrics.append(
                make_metric(
                    key="sys.epoll.events_s",
                    name="epoll event rate",
                    category="system",
                    unit="events/s",
                    direction="higher",
                    samples=[events / elapsed],
                    description="socketpair readiness events processed through epoll",
                    scored=False,
                    weight=0.0,
                    metadata={"events": events, "elapsed_s": round(elapsed, 3)},
                )
            )
        except OSError as exc:
            result.warnings.append(f"epoll probe skipped: {exc}")
        finally:
            with contextlib.suppress(OSError):
                epoll.unregister(left.fileno())
            epoll.close()
            left.close()
            right.close()

    def _context_switch(self, ctx: RunContext, result: BenchmarkResult, seconds: float) -> None:
        # Two one-byte pipes; each round-trip forces a scheduler wake-up.
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        started = time.perf_counter()
        fork = os.fork  # type: ignore[attr-defined]
        pid = fork()
        if pid == 0:
            try:
                os.close(in_w)
                os.close(out_r)
                while True:
                    data = os.read(in_r, 1)
                    if not data:
                        break
                    os.write(out_w, b"x")
                os._exit(0)
            except BaseException:
                os._exit(1)
        os.close(in_r)
        os.close(out_w)
        rounds = 0
        try:
            while time.perf_counter() - started < seconds:
                os.write(in_w, b"x")
                os.read(out_r, 1)
                rounds += 1
        except OSError as exc:
            result.warnings.append(f"context-switch ping-pong stopped: {exc}")
        finally:
            with contextlib.suppress(OSError):
                os.close(in_w)
            with contextlib.suppress(OSError):
                os.close(out_r)
            with contextlib.suppress(OSError):
                os.waitpid(pid, 0)
        elapsed = max(1e-9, time.perf_counter() - started)
        result.metrics.append(
            make_metric(
                key="sys.pipe_roundtrip.rate_s",
                name="Pipe round-trip rate",
                category="system",
                unit="round-trips/s",
                direction="higher",
                samples=[rounds / elapsed],
                description="one-byte pipe ping-pong between parent and child",
                scored=False,
                weight=0.0,
                metadata={"rounds": rounds, "elapsed_s": round(elapsed, 3)},
            )
        )
