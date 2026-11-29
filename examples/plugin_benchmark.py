"""Example svbench benchmark plugin.

Install a package containing this class and register it under the
``svbench.benchmarks`` entry-point group.  The metric is informational (weight 0)
until a documented baseline is added; svbench never invents a score.
"""

from __future__ import annotations

from svbench.benchmarks.base import Benchmark, MetricSpec, Sampler
from svbench.benchmarks.context import RunContext
from svbench.models import BenchmarkResult


class ExamplePluginBenchmark(Benchmark):
    id = "example.python_startup"
    category = "system"
    name = "Python startup latency"
    description = "Measures interpreter startup as an example third-party benchmark"

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        import sys

        return (sys.executable is not None, "no Python interpreter")

    def plan(self, ctx: RunContext):
        return super().plan(ctx)

    def run(self, ctx: RunContext) -> BenchmarkResult:
        result = self.new_result()
        sampler = Sampler(ctx, result)

        import sys

        def startup_ms(index: int) -> float:
            outcome = ctx.runner.run(
                [sys.executable, "-c", "pass"],
                timeout=15,
            )
            if not outcome.ok:
                raise RuntimeError(outcome.error or outcome.stderr[-200:])
            return outcome.duration_s * 1000.0

        sampler.measure(
            startup_ms,
            MetricSpec(
                key="sys.python.startup_ms",
                name="Python startup latency",
                unit="ms",
                direction="lower",
                description="python3 -c pass wall time (informational plugin example)",
                weight=0.0,
                scored=False,
                source="plugin",
                min_value=0.1,
                max_value=60_000.0,
            ),
            metadata={"plugin": "example"},
        )
        result.status = "ok" if result.metrics else "invalid"
        result.metadata["plugin_example"] = True
        return result
