"""Benchmark protocol, measurement sampler and safe execution wrapper."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from svbench.benchmarks.context import RunContext
from svbench.discovery.thermal import (
    rapl_energy_snapshot,
    thermal_snapshot,
)
from svbench.errors import BenchmarkError
from svbench.logging_utils import get_logger
from svbench.models import (
    BenchmarkResult,
    Category,
    Direction,
    Metric,
    ThermalSample,
    make_metric,
)
from svbench.timeutil import iso_now
from svbench.utils.stats import percentile

_LOG = get_logger(__name__)


class SkippedBenchmark(BenchmarkError):
    """Raised when a benchmark cannot run on this host; not a failure."""


@dataclass
class MetricSpec:
    key: str
    name: str
    unit: str
    direction: Direction
    description: str = ""
    weight: float = 1.0
    scored: bool = True
    source: str = "builtin"
    min_value: float | None = 0.0
    max_value: float | None = None
    outlier_method: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class PlanItem:
    description: str
    argv: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    builtin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "argv": self.argv,
            "notes": self.notes,
            "builtin": self.builtin,
        }


class Benchmark:
    """Base class for benchmark plugins."""

    id: str = "unnamed"
    category: Category = "system"
    name: str = "Unnamed benchmark"
    description: str = ""
    requires_root: bool = False
    external_tools: tuple[str, ...] = ()

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        return [
            PlanItem(
                description=f"{self.name}: {self.description or 'built-in workload'}",
                builtin=True,
                notes=["executed with the built-in engine; no external command"],
            )
        ]

    def run(self, ctx: RunContext) -> BenchmarkResult:
        raise NotImplementedError

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        return True, ""

    def new_result(self) -> BenchmarkResult:
        return BenchmarkResult(benchmark_id=self.id, category=self.category, started_at=iso_now())


class Sampler:
    """Runs a workload N times, rejects outliers and emits auditable metrics."""

    def __init__(self, ctx: RunContext, result: BenchmarkResult) -> None:
        self.ctx = ctx
        self.result = result
        self.warnings: list[str] = result.warnings
        self._existing = {m.key for m in result.metrics}
        self.last_durations_s: list[float] = []

    def _validate(self, spec: MetricSpec, value: float) -> tuple[bool, str]:
        if not isinstance(value, int | float) or not math.isfinite(float(value)):
            return False, "non-finite value"
        numeric = float(value)
        if spec.min_value is not None and numeric < spec.min_value:
            return False, f"below sanity minimum {spec.min_value:g}"
        if spec.max_value is not None and numeric > spec.max_value:
            return False, f"above sanity maximum {spec.max_value:g}"
        return True, ""

    def measure_multi(
        self,
        fn: Callable[[int], Mapping[str, float]],
        specs: Sequence[MetricSpec],
        *,
        runs: int | None = None,
        warmup: int | None = None,
        metadata: Mapping[str, Any] | None = None,
        duration_hint: str | None = None,
    ) -> dict[str, Metric]:
        if not specs:
            return {}
        sample_count = runs if runs is not None else self.ctx.runs
        warmup_count = warmup if warmup is not None else self.ctx.warmup_runs
        if sample_count < 1:
            raise BenchmarkError("sample count must be >= 1")
        keys = [spec.key for spec in specs]
        if len(set(keys)) != len(keys):
            raise BenchmarkError(f"duplicate metric keys in benchmark {self.result.benchmark_id}")
        if any(key in self._existing for key in keys):
            raise BenchmarkError(f"metric key already recorded: {self.result.benchmark_id}")

        self.ctx.progress.update(0.0, duration_hint or self.name_hint())
        for index in range(max(0, warmup_count)):
            self.ctx.progress.update(
                index / max(1, sample_count + warmup_count) * 0.5,
                f"warm-up {index + 1}/{warmup_count}",
            )
            fn(-1 - index)  # warm-up results are intentionally discarded
        self.result.metadata["warmup_runs"] = max(0, warmup_count)

        samples: dict[str, list[float]] = {key: [] for key in keys}
        rejected: dict[str, int] = {key: 0 for key in keys}
        failures = 0
        self.last_durations_s = []
        for index in range(sample_count):
            started = time.perf_counter()
            try:
                values = fn(index)
            except Exception as exc:
                failures += 1
                message = f"run {index + 1}/{sample_count} failed: {type(exc).__name__}: {exc}"
                _LOG.warning("%s: %s", self.result.benchmark_id, message)
                self.warnings.append(message)
                continue
            elapsed = time.perf_counter() - started
            self.last_durations_s.append(elapsed)
            for spec in specs:
                if spec.key not in values:
                    failures += 1
                    rejected[spec.key] += 1
                    self.warnings.append(f"run {index + 1} did not produce {spec.key}")
                    continue
                value = float(values[spec.key])
                valid, reason = self._validate(spec, value)
                if not valid:
                    failures += 1
                    rejected[spec.key] += 1
                    _LOG.warning(
                        "%s %s rejected: %s (value=%r)",
                        self.result.benchmark_id,
                        spec.key,
                        reason,
                        value,
                    )
                    self.warnings.append(f"discarded {spec.key} sample {value!r}: {reason}")
                    continue
                samples[spec.key].append(value)
            self.ctx.progress.update(
                0.5 + 0.5 * (index + 1) / sample_count,
                f"sample {index + 1}/{sample_count}",
            )

        if failures and not any(samples.values()):
            raise BenchmarkError("every measurement run failed or was rejected")

        base_metadata: dict[str, Any] = {
            "runs_requested": sample_count,
            "runs_completed": len(self.last_durations_s),
            "run_durations_s": [round(v, 4) for v in self.last_durations_s],
            "engine": "svbench",
        }
        if self.last_durations_s:
            base_metadata.update(
                {
                    "run_duration_p50_ms": round(percentile(self.last_durations_s, 50) * 1000, 3),
                    "run_duration_p95_ms": round(percentile(self.last_durations_s, 95) * 1000, 3),
                    "run_duration_p99_ms": round(percentile(self.last_durations_s, 99) * 1000, 3),
                }
            )
        if metadata:
            base_metadata.update(metadata)

        produced: dict[str, Metric] = {}
        for spec in specs:
            values_for_metric = samples[spec.key]
            if not values_for_metric:
                self.warnings.append(f"no valid samples for {spec.key}; metric omitted")
                continue
            metric_metadata = dict(base_metadata)
            metric_metadata.update(spec.metadata)
            if rejected[spec.key]:
                metric_metadata["discarded_samples"] = rejected[spec.key]
            metric = make_metric(
                key=spec.key,
                name=spec.name,
                category=self.result.category,
                unit=spec.unit,
                direction=spec.direction,
                samples=values_for_metric,
                description=spec.description,
                source=spec.source,
                weight=spec.weight,
                scored=spec.scored,
                outlier_method=spec.outlier_method or self.ctx.config.outlier_method,
                metadata=metric_metadata,
            )
            if metric.stats.cv > 0.10 and len(values_for_metric) >= 3:
                message = (
                    f"{spec.name} variance is high (CV {metric.stats.cv:.1%}); "
                    "confidence reduced for this metric"
                )
                if message not in self.warnings:
                    self.warnings.append(message)
                metric.metadata["high_variance"] = True
            if len(values_for_metric) == 1:
                metric.metadata["single_sample"] = True
                message = f"{spec.name} measured only once; no variance estimate is available"
                if message not in self.warnings:
                    self.warnings.append(message)
            self.result.metrics.append(metric)
            self._existing.add(spec.key)
            produced[spec.key] = metric
        return produced

    def measure(
        self,
        fn: Callable[[int], float],
        spec: MetricSpec,
        *,
        runs: int | None = None,
        warmup: int | None = None,
        metadata: Mapping[str, Any] | None = None,
        duration_hint: str | None = None,
    ) -> Metric | None:
        result = self.measure_multi(
            lambda index: {spec.key: float(fn(index))},
            [spec],
            runs=runs,
            warmup=warmup,
            metadata=metadata,
            duration_hint=duration_hint,
        )
        return result.get(spec.key)

    def name_hint(self) -> str:
        return self.result.benchmark_id


class ThermalRecorder:
    def __init__(self, ctx: RunContext, interval_s: float = 1.0) -> None:
        self.ctx = ctx
        self.interval_s = interval_s
        self.samples: list[ThermalSample] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = 0.0
        self.rapl_before: dict[str, int] = {}
        self.rapl_after: dict[str, int] = {}
        self.warnings: list[str] = []

    def start(self) -> None:
        self._started = time.monotonic()
        try:
            self.rapl_before = rapl_energy_snapshot(
                self.ctx.fs, self.ctx.hardware.thermal.rapl_domains
            )
            self.samples.append(thermal_snapshot(self.ctx.fs, 0.0))
        except Exception as exc:
            self.warnings.append(f"thermal baseline sample failed: {exc}")
        self._thread = threading.Thread(target=self._loop, name="svbench-thermal", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.samples.append(thermal_snapshot(self.ctx.fs, time.monotonic() - self._started))
            except Exception as exc:
                self.warnings.append(f"thermal sample failed: {exc}")
                break

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        try:
            self.samples.append(thermal_snapshot(self.ctx.fs, time.monotonic() - self._started))
            self.rapl_after = rapl_energy_snapshot(
                self.ctx.fs, self.ctx.hardware.thermal.rapl_domains
            )
        except Exception as exc:
            self.warnings.append(f"thermal final sample failed: {exc}")

    @staticmethod
    def _delta(first: int | None, last: int | None) -> int | None:
        if first is None or last is None:
            return None
        return max(0, last - first)

    def summary(self, duration_s: float) -> dict[str, Any]:
        package_values = [s.package_temp_c for s in self.samples if s.package_temp_c is not None]
        core_values = [s.max_core_temp_c for s in self.samples if s.max_core_temp_c is not None]
        first_thermal = next(
            (
                s.thermal_throttle_events
                for s in self.samples
                if s.thermal_throttle_events is not None
            ),
            None,
        )
        last_thermal = next(
            (
                s.thermal_throttle_events
                for s in reversed(self.samples)
                if s.thermal_throttle_events is not None
            ),
            None,
        )
        first_power = next(
            (s.power_throttle_events for s in self.samples if s.power_throttle_events is not None),
            None,
        )
        last_power = next(
            (
                s.power_throttle_events
                for s in reversed(self.samples)
                if s.power_throttle_events is not None
            ),
            None,
        )
        summary: dict[str, Any] = {
            "sample_count": len(self.samples),
            "peak_package_c": max(package_values) if package_values else None,
            "peak_core_c": max(core_values) if core_values else None,
            "thermal_throttle_events_delta": self._delta(first_thermal, last_thermal),
            "package_throttle_events_delta": self._delta(first_power, last_power),
        }
        if self.rapl_before and self.rapl_after and duration_s > 0:
            power: dict[str, float] = {}
            for name, before in self.rapl_before.items():
                after = self.rapl_after.get(name)
                if after is not None and after >= before:
                    power[name] = round((after - before) / 1_000_000 / duration_s, 2)
            if power:
                summary["rapl_power_w"] = power
        return summary


@dataclass
class ExecutionHooks:
    on_result: Callable[[BenchmarkResult], None] | None = None
    checkpoint: Callable[[], None] | None = None


def execute_benchmark(
    benchmark: Benchmark, ctx: RunContext, hooks: ExecutionHooks | None = None
) -> BenchmarkResult:
    """Execute one benchmark, capturing partial metrics and never crashing the run."""
    hooks = hooks or ExecutionHooks()
    result = benchmark.new_result()
    started = time.time()
    monotonic_started = time.monotonic()
    load_before = ctx.hardware.os.loadavg
    available, reason = (True, "")
    try:
        available, reason = benchmark.available(ctx)
    except Exception as exc:
        result.warnings.append(f"availability check failed: {exc}")
    if not available:
        result.status = "skipped"
        result.errors.append(reason or "benchmark not available")
        result.duration_s = 0.0
        if hooks.on_result:
            hooks.on_result(result)
        if hooks.checkpoint:
            hooks.checkpoint()
        return result

    recorder = ThermalRecorder(ctx)
    try:
        recorder.start()
        try:
            produced = benchmark.run(ctx)
            # The benchmark may return its own result object; merge our metadata.
            if produced is not result:
                result = produced
        except SkippedBenchmark as exc:
            result.status = "skipped"
            result.errors.append(str(exc))
        except Exception as exc:
            result.status = "failed"
            result.errors.append(f"{type(exc).__name__}: {exc}")
            _LOG.exception("benchmark %s failed", benchmark.id)
        finally:
            recorder.stop()
    finally:
        duration = time.monotonic() - monotonic_started

    result.duration_s = round(result.duration_s or duration, 3)
    result.thermal = recorder.samples
    thermal_summary = recorder.summary(max(0.001, duration))
    result.metadata.setdefault("thermal", {}).update(thermal_summary)
    result.warnings.extend(w for w in recorder.warnings if w not in result.warnings)
    result.metadata.update(
        {
            "load_before": list(load_before) if load_before else None,
            "load_after": list(ctx.hardware.os.loadavg) if ctx.hardware.os.loadavg else None,
            "started_unix": round(started, 3),
            "governor": ctx.hardware.cpu.governor,
            "turbo_enabled": ctx.hardware.cpu.turbo_enabled,
            "affinity": ctx.hardware.virtualization.cpu_affinity,
            "tools": {
                name: bool(tool.available)
                for name in benchmark.external_tools
                if (tool := ctx.environment.tool(name)) is not None
            },
        }
    )
    if recorder.warnings:
        result.metadata["thermal_warnings"] = recorder.warnings
    if result.status == "ok" and not result.metrics:
        result.status = "invalid"
        result.errors.append("benchmark produced no valid metrics")
    elif result.status == "ok" and result.errors:
        result.status = "partial"
    if result.status == "ok" and any(w.startswith("discarded") for w in result.warnings):
        # Discarded samples are noteworthy but do not invalidate the median.
        result.status = "partial"
    if result.metrics:
        durations = [m.metadata.get("run_durations_s", []) for m in result.metrics]
        if durations and all(len(d) < 3 for d in durations):
            result.warnings.append("fewer than 3 measured runs: confidence interval is weak")
    if result.status != "skipped" and result.duration_s <= 0:
        result.duration_s = round(duration, 3)
    ctx.progress.finish(benchmark.id, result.status)
    if hooks.on_result:
        hooks.on_result(result)
    if hooks.checkpoint:
        hooks.checkpoint()
    return result
