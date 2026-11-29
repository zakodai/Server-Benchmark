"""Benchmarks and the resumable execution loop."""

from __future__ import annotations

import time
from collections.abc import Callable

from svbench.benchmarks.base import (
    Benchmark,
    ExecutionHooks,
    MetricSpec,
    PlanItem,
    Sampler,
    SkippedBenchmark,
    execute_benchmark,
)
from svbench.benchmarks.context import ProgressSink, RunContext
from svbench.logging_utils import get_logger
from svbench.models import BenchmarkResult

_LOG = get_logger(__name__)


def run_benchmarks(
    benchmarks: list[Benchmark],
    ctx: RunContext,
    *,
    on_result: Callable[[BenchmarkResult], None] | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> list[BenchmarkResult]:
    results: list[BenchmarkResult] = []
    hooks = ExecutionHooks(on_result=on_result, checkpoint=checkpoint)
    for benchmark in benchmarks:
        ctx.progress.stage(benchmark.id, benchmark.description)
        started = time.monotonic()
        result = execute_benchmark(benchmark, ctx, hooks)
        results.append(result)
        _LOG.info(
            "benchmark %s finished: %s (%.1fs)",
            benchmark.id,
            result.status,
            time.monotonic() - started,
        )
    return results


__all__ = [
    "Benchmark",
    "ExecutionHooks",
    "MetricSpec",
    "PlanItem",
    "ProgressSink",
    "RunContext",
    "Sampler",
    "SkippedBenchmark",
    "execute_benchmark",
    "run_benchmarks",
]
