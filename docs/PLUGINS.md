# Writing benchmark plugins

svbench loads plugins from the Python entry-point group `svbench.benchmarks`. A plugin is a
subclass or instance of `svbench.benchmarks.base.Benchmark`.

## Minimal plugin

```python
from __future__ import annotations

from svbench.benchmarks.base import Benchmark, MetricSpec, Sampler
from svbench.benchmarks.context import RunContext
from svbench.models import BenchmarkResult


class WidgetBenchmark(Benchmark):
    id = "acme.widget"
    category = "system"          # cpu | memory | storage | network | system
    name = "ACME widget throughput"
    description = "Measures widget operations through the ACME daemon"
    external_tools = ("acme-cli",)

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        tool = ctx.environment.tool("acme-cli")
        return (tool.available, "acme-cli not installed") if tool else (False, "acme-cli not installed")

    def run(self, ctx: RunContext) -> BenchmarkResult:
        result = self.new_result()
        sampler = Sampler(ctx, result)

        def sample(index: int) -> float:
            seconds = ctx.duration("system") if index >= 0 else 0.5
            outcome = ctx.runner.run(
                ["acme-cli", "bench", "--seconds", str(seconds)],
                timeout=seconds + 30,
            )
            if not outcome.ok:
                raise RuntimeError(outcome.error or outcome.stderr[-200:])
            return float(outcome.stdout.strip())

        sampler.measure(
            sample,
            MetricSpec(
                key="sys.acme.widget_ops_s",
                name="ACME widget ops/s",
                unit="ops/s",
                direction="higher",
                description="documented ACME workload",
                weight=0.0,        # unscored unless a baseline exists
                source="acme-cli",
                min_value=0.0,
                max_value=10_000_000,
            ),
            metadata={"command": "acme-cli bench"},
        )
        result.status = "ok" if result.metrics else "invalid"
        return result
```

Register it in the plugin package's `pyproject.toml`:

```toml
[project.entry-points."svbench.benchmarks"]
acme = "acme_svbench:WidgetBenchmark"
```

Install the plugin into the same environment and run `svbench run --only system`. Plugins are
isolated: an exception is recorded as a failed benchmark, not a crashed run.

## Rules and expectations

- **Never fabricate values.** A plugin must measure its metric; use `weight=0,
  scored=False` until a documented baseline entry exists.
- **Be safe.** Default to read-only. If you write, require explicit user opt-in and clean up
  unique temporary files.
- **Use the context.** Use `ctx.runner` (argv lists, no shell), `ctx.duration(category)`,
  `ctx.runs`, `ctx.pinned_to()`, `ctx.taskset_prefix()`, `ctx.progress`, and
  `ctx.hardware`/`ctx.environment` for discovery.
- **Respect the sampler.** Return raw per-run samples through `Sampler.measure` so outliers,
  statistics and confidence work. Give an honest sanity range via `min_value`/`max_value`.
- **Use stable metric keys and units.** They are the baseline lookup key. Do not change a
  key's meaning without a methodology version bump.
- **No hidden network access.** Network benchmarks must use explicitly supplied endpoints.
- **Do not call `sys.exit` or signal the parent.** Raise a normal exception; the executor
  records it.
- **Test with a mocked runner.** See `tests/test_benchmarks_base.py` for a pattern.

## Adding baselines for a plugin metric

Add a class/metric in YAML (or a user override):

```yaml
classes:
  - id: acme-widget-v1
    kind: system
    name: ACME widget server
    confidence: 0.8
    metrics:
      sys.acme.widget_ops_s:
        expected: 50000
        p5: 40000
        p95: 60000
        direction: higher
        unit: ops/s
        method: acme-cli bench --seconds 5
```

The scorer will pick it up automatically if the measured metric reaches the score engine
with that key, category and unit. Until then it remains a reported, unscored metric.
