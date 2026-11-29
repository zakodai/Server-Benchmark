"""Deserialize serialized benchmark results for checkpoint resume."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from svbench.models import (
    BenchmarkResult,
    BenchmarkStatus,
    Category,
    Direction,
    Metric,
    ThermalSample,
)
from svbench.utils.stats import SampleStats


def _stats(raw: Mapping[str, Any]) -> SampleStats:
    return SampleStats(
        n_input=int(raw.get("n_input", 0)),
        n_used=int(raw.get("n_used", 0)),
        median=float(raw.get("median", 0)),
        mean=float(raw.get("mean", 0)),
        stddev=float(raw.get("stddev", 0)),
        cv=float(raw.get("cv", 0)),
        minimum=float(raw.get("min", 0)),
        maximum=float(raw.get("max", 0)),
        p50=float(raw.get("p50", 0)),
        p95=float(raw.get("p95", 0)),
        p99=float(raw.get("p99", 0)),
        mad=float(raw.get("mad", 0)),
        sem=float(raw.get("sem", 0)),
        outliers_removed=int(raw.get("outliers_removed", 0)),
        iqr_low=float(raw.get("iqr_low", 0)),
        iqr_high=float(raw.get("iqr_high", 0)),
        insufficient_samples=bool(raw.get("insufficient_samples", False)),
    )


def metric_from_dict(raw: Mapping[str, Any]) -> Metric:
    return Metric(
        key=str(raw["key"]),
        name=str(raw.get("name", raw["key"])),
        category=cast(Category, raw.get("category", "system")),
        unit=str(raw.get("unit", "")),
        direction=cast(Direction, raw.get("direction", "higher")),
        value=float(raw.get("value", 0)),
        samples=[float(v) for v in raw.get("samples", [])],
        stats=_stats(raw.get("stats", {})),
        description=str(raw.get("description", "")),
        source=str(raw.get("source", "builtin")),
        scored=bool(raw.get("scored", True)),
        weight=float(raw.get("weight", 1.0)),
        metadata=dict(raw.get("metadata", {})),
    )


def benchmark_result_from_dict(raw: Mapping[str, Any]) -> BenchmarkResult:
    thermal = [
        ThermalSample(
            elapsed_s=float(item.get("elapsed_s", 0)),
            package_temp_c=item.get("package_temp_c"),
            max_core_temp_c=item.get("max_core_temp_c"),
            freq_mhz=item.get("freq_mhz"),
            thermal_throttle_events=item.get("thermal_throttle_events"),
            power_throttle_events=item.get("power_throttle_events"),
        )
        for item in raw.get("thermal", [])
        if isinstance(item, dict)
    ]
    return BenchmarkResult(
        benchmark_id=str(raw["benchmark_id"]),
        category=cast(Category, raw.get("category", "system")),
        status=cast(BenchmarkStatus, raw.get("status", "ok")),
        started_at=str(raw.get("started_at", "")),
        duration_s=float(raw.get("duration_s", 0)),
        metrics=[metric_from_dict(m) for m in raw.get("metrics", []) if isinstance(m, dict)],
        warnings=[str(w) for w in raw.get("warnings", [])],
        errors=[str(e) for e in raw.get("errors", [])],
        metadata=dict(raw.get("metadata", {})),
        thermal=thermal,
    )
