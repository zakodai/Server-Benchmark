from __future__ import annotations

import pytest

from svbench.benchmarks.base import (
    Benchmark,
    ExecutionHooks,
    MetricSpec,
    Sampler,
    execute_benchmark,
)
from svbench.errors import BenchmarkError
from svbench.models import BenchmarkResult


class FakeBenchmark(Benchmark):
    id = "fake.benchmark"
    category = "cpu"
    name = "Fake"

    def __init__(self, values: list[float], *, fail: bool = False, skip: bool = False) -> None:
        self.values = values
        self.fail = fail
        self.skip = skip
        self.warmups = 0

    def available(self, ctx) -> tuple[bool, str]:
        if self.skip:
            return False, "not supported in test"
        return True, ""

    def run(self, ctx) -> BenchmarkResult:
        if self.fail:
            raise RuntimeError("deliberate failure")
        result = self.new_result()
        sampler = Sampler(ctx, result)

        def workload(index: int) -> float:
            if index < 0:
                self.warmups += 1
                return 0.0
            return self.values[index]

        sampler.measure(
            workload,
            MetricSpec(
                key="fake.value",
                name="Fake value",
                unit="units",
                direction="higher",
                max_value=10_000,
            ),
            runs=len(self.values),
            warmup=1,
        )
        result.status = "ok" if result.metrics else "invalid"
        return result


def test_execute_benchmark_samples_and_warmup(run_context) -> None:
    benchmark = FakeBenchmark([10.0, 12.0, 11.0])
    result = execute_benchmark(benchmark, run_context)
    assert result.status == "ok"
    metric = result.metric("fake.value")
    assert metric is not None
    assert metric.stats.n_used == 3
    assert metric.value == 11.0
    assert benchmark.warmups == 1
    assert result.metadata["warmup_runs"] == 1
    assert result.metadata["thermal"]


def test_outliers_are_removed(run_context) -> None:
    benchmark = FakeBenchmark([10.0, 10.0, 10.0, 1000.0])
    result = execute_benchmark(benchmark, run_context)
    metric = result.metric("fake.value")
    assert metric is not None
    assert metric.value == 10.0
    assert metric.stats.outliers_removed == 1


def test_invalid_samples_are_discarded(run_context) -> None:
    benchmark = FakeBenchmark([10.0, -1.0, float("nan"), 12.0])
    result = execute_benchmark(benchmark, run_context)
    metric = result.metric("fake.value")
    assert metric is not None
    assert all(sample >= 0 for sample in metric.samples)
    assert result.warnings


def test_failed_benchmark_does_not_raise(run_context) -> None:
    result = execute_benchmark(FakeBenchmark([1.0], fail=True), run_context)
    assert result.status == "failed"
    assert "deliberate failure" in " ".join(result.errors)


def test_skipped_benchmark(run_context) -> None:
    result = execute_benchmark(FakeBenchmark([1.0], skip=True), run_context)
    assert result.status == "skipped"
    assert "not supported" in " ".join(result.errors)


def test_sampler_all_runs_failing_raises(run_context) -> None:
    class Exploding(Benchmark):
        id = "boom"
        category = "cpu"

        def run(self, ctx):
            result = self.new_result()
            sampler = Sampler(ctx, result)

            def fail(_index: int) -> float:
                raise ValueError("nope")

            sampler.measure(
                fail,
                MetricSpec(key="x", name="x", unit="u", direction="higher"),
                runs=2,
                warmup=0,
            )
            return result

    result = execute_benchmark(Exploding(), run_context)
    assert result.status == "failed"


def test_execution_hooks_and_checkpoint(run_context) -> None:
    calls: list[str] = []
    hooks = ExecutionHooks(
        on_result=lambda result: calls.append(result.benchmark_id),
        checkpoint=lambda: calls.append("checkpoint"),
    )
    execute_benchmark(FakeBenchmark([1.0]), run_context, hooks)
    assert calls == ["fake.benchmark", "checkpoint"]


def test_sampler_duplicate_metric_rejected(run_context) -> None:
    result = BenchmarkResult(benchmark_id="dup", category="cpu")
    sampler = Sampler(run_context, result)
    spec = MetricSpec(key="dup", name="dup", unit="u", direction="higher")
    sampler.measure(lambda _i: 1.0, spec, runs=1, warmup=0)
    with pytest.raises(BenchmarkError):
        sampler.measure(lambda _i: 1.0, spec, runs=1, warmup=0)
