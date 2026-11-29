from __future__ import annotations

from typing import Any

import pytest

from helpers import benchmark, make_metric
from svbench.baselines import load_baseline_db
from svbench.config import RunConfig
from svbench.models import HealthStatus
from svbench.scoring.engine import ScoreEngine, _prepare_metric, _score_lower
from svbench.utils.stats import summarize

CPU_WEIGHTS = {
    "cpu.single.sha256_mb_s": 0.35,
    "cpu.multi.sha256_mb_s": 0.35,
    "cpu.single.zlib_mb_s": 0.15,
    "cpu.single.prime_sieve_mops_s": 0.15,
}
MEM_WEIGHTS = {
    "mem.copy_mb_s": 0.25,
    "mem.copy_multi_mb_s": 0.30,
    "mem.latency_ns": 0.30,
    "mem.stream_triad_mb_s": 0.15,
}


def exact_hardware(epyc_hardware):
    hardware = epyc_hardware
    hardware.cpu.physical_cores = 192
    hardware.cpu.cores_per_socket = 96
    hardware.cpu.sockets = 2
    hardware.cpu.logical_threads = 384
    hardware.cpu.governor = "performance"
    hardware.cpu.turbo_enabled = True
    hardware.memory.memory_type = "DDR5"
    hardware.memory.speed_mts = 4800
    hardware.memory.available_gib = hardware.memory.total_gib
    hardware.os.loadavg = (0.1, 0.1, 0.1)
    hardware.virtualization.is_virtualized = False
    hardware.virtualization.hypervisor = None
    return hardware


def metrics_for(cls, category: str, weights: dict[str, float]) -> list[Any]:
    metrics = []
    for key, baseline in cls.metrics.items():
        if not (
            (category == "cpu" and key.startswith("cpu."))
            or (category == "memory" and key.startswith("mem."))
        ):
            continue
        metadata = (
            {"workers": 16} if key in {"cpu.multi.sha256_mb_s", "mem.copy_multi_mb_s"} else {}
        )
        metrics.append(
            make_metric(
                key,
                baseline.expected,
                category=category,
                unit=baseline.unit,
                direction=baseline.direction,
                weight=weights.get(key, 1.0),
                metadata=metadata,
            )
        )
    return metrics


def engine_for(config: RunConfig) -> tuple[ScoreEngine, Any]:
    db = load_baseline_db()
    return ScoreEngine(db, config), db.by_id("amd-epyc-9654-2s-ddr5-4800")


def test_expected_values_score_100(epyc_hardware, run_config, epyc_environment) -> None:
    hardware = exact_hardware(epyc_hardware)
    env = epyc_environment
    env.effective_cores = 384
    engine, cls = engine_for(run_config)
    assert cls is not None
    results = [
        benchmark("cpu", metrics_for(cls, "cpu", CPU_WEIGHTS), "cpu.builtin"),
        benchmark("memory", metrics_for(cls, "memory", MEM_WEIGHTS), "memory.builtin"),
    ]
    score = engine.score(hardware, env, results)
    assert score.valid
    assert score.composite >= 99.0
    assert score.subscore("cpu") is not None
    assert score.subscore("cpu").score == 100.0
    assert score.baseline_matches["cpu"].exact is True
    assert 0 <= score.composite_ci_low <= score.composite <= score.composite_ci_high <= 100


def test_floor_scores_zero(epyc_hardware, run_config, epyc_environment) -> None:
    hardware = exact_hardware(epyc_hardware)
    env = epyc_environment
    engine, cls = engine_for(run_config)
    assert cls is not None
    cpu_metrics = metrics_for(cls, "cpu", CPU_WEIGHTS)
    baseline = cls.metrics["cpu.single.sha256_mb_s"]
    for metric in cpu_metrics:
        if metric.key == "cpu.single.sha256_mb_s":
            metric.value = baseline.expected * 0.5
            metric.samples = [metric.value] * 5
            metric.stats = summarize(metric.samples)
    score = engine.score(
        hardware,
        env,
        [benchmark("cpu", cpu_metrics, "cpu.builtin")],
    )
    target = next(m for m in score.metric_scores if m.key == "cpu.single.sha256_mb_s")
    assert target.score == pytest.approx(0.0)
    assert score.composite < 100


def test_thermal_penalty_applied(epyc_hardware, run_config, epyc_environment) -> None:
    hardware = exact_hardware(epyc_hardware)
    env = epyc_environment
    engine, cls = engine_for(run_config)
    assert cls is not None
    results = [
        benchmark("cpu", metrics_for(cls, "cpu", CPU_WEIGHTS), "cpu.builtin"),
        benchmark("memory", metrics_for(cls, "memory", MEM_WEIGHTS), "memory.builtin"),
    ]
    results[0].metadata["thermal"] = {
        "thermal_throttle_events_delta": 20,
        "package_throttle_events_delta": 5,
        "peak_package_c": 96,
    }
    score = engine.score(hardware, env, results)
    thermal = [p for p in score.deductions if p.code == "thermal_throttling"]
    assert thermal
    assert thermal[0].points > 0
    assert score.composite < 99


def test_smart_failure_caps_storage(epyc_hardware, run_config, epyc_environment) -> None:
    hardware = exact_hardware(epyc_hardware)
    env = epyc_environment
    hardware.storage[0].smart.status = HealthStatus.FAILING
    db = load_baseline_db()
    storage_cls = db.by_id("storage-nvme-gen4")
    assert storage_cls is not None
    storage_metrics = [
        make_metric(
            key,
            baseline.expected,
            category="storage",
            unit=baseline.unit,
            direction=baseline.direction,
            weight=1.0,
        )
        for key, baseline in storage_cls.metrics.items()
    ]
    storage_result = benchmark("storage", storage_metrics, "storage.fio")
    storage_result.metadata["device_class"] = "nvme-gen4"
    storage_result.metadata["device_name"] = hardware.storage[0].name
    engine = ScoreEngine(db, run_config)
    cpu_cls = db.by_id("amd-epyc-9654-2s-ddr5-4800")
    assert cpu_cls is not None
    score = engine.score(
        hardware,
        env,
        [
            benchmark("cpu", metrics_for(cpu_cls, "cpu", CPU_WEIGHTS), "cpu.builtin"),
            storage_result,
        ],
    )
    storage = score.subscore("storage")
    assert storage is not None
    assert storage.score <= 40
    assert any(d.code == "smart_health_cap" for d in score.deductions)


def test_zero_expected_lower_metric() -> None:
    ratio, _note = _score_lower(0.0, 0.0, 500.0)
    assert ratio == 1.0
    ratio, _note = _score_lower(500.0, 0.0, 500.0)
    assert ratio == 0.0


def test_per_worker_scaling(epyc_hardware, run_config) -> None:
    db = load_baseline_db()
    cls = db.by_id("amd-epyc-9654-2s-ddr5-4800")
    assert cls is not None
    baseline = cls.metrics["cpu.multi.sha256_mb_s"]
    sample = make_metric(
        "cpu.multi.sha256_mb_s",
        baseline.expected * 0.5,
        category="cpu",
        unit=baseline.unit,
        weight=0.35,
        metadata={"workers": 8},
    )
    prepared = _prepare_metric(
        sample,
        baseline,
        match_confidence=0.9,
        config=run_config,
    )
    assert prepared is not None
    assert prepared.expected == pytest.approx(baseline.expected * 0.5)
    assert "scaled" in prepared.note


def test_high_variance_caps_credit(epyc_hardware, run_config, epyc_environment) -> None:
    hardware = exact_hardware(epyc_hardware)
    env = epyc_environment
    engine, cls = engine_for(run_config)
    assert cls is not None
    cpu_metrics = metrics_for(cls, "cpu", CPU_WEIGHTS)
    for metric in cpu_metrics:
        if metric.key == "cpu.single.sha256_mb_s":
            metric.samples = [500.0, 4000.0, 500.0, 4000.0, 500.0]
            metric.stats = summarize(metric.samples)
            metric.value = metric.stats.median
    score = engine.score(hardware, env, [benchmark("cpu", cpu_metrics, "cpu.builtin")])
    target = next(m for m in score.metric_scores if m.key == "cpu.single.sha256_mb_s")
    assert target.variance_capped is True
    assert target.raw_score <= 100
    assert any(d.code == "high_variance" for d in score.deductions)


def test_low_match_is_not_scored(epyc_hardware, run_config, epyc_environment) -> None:
    hardware = exact_hardware(epyc_hardware)
    hardware.cpu.model = "Mystery CPU 9999"
    hardware.cpu.microarchitecture = "unknown"
    hardware.cpu.vendor = "Unknown"
    hardware.memory.speed_mts = None
    env = epyc_environment
    engine = ScoreEngine(load_baseline_db(), run_config)
    result = benchmark(
        "cpu",
        [make_metric("cpu.single.sha256_mb_s", 1000, category="cpu", weight=1.0)],
    )
    score = engine.score(hardware, env, [result])
    assert score.valid is False
    assert score.composite == 0
    assert score.subscore("cpu") is None
