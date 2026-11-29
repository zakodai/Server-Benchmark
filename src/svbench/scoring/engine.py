"""Transparent baseline-relative scoring.

No machine learning and no invented values: every composite point comes from a
measured metric, a documented baseline band, a documented rubric (system
efficiency) or an explicit penalty.  See docs/scoring.md for the exact formulas.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from svbench import METHODOLOGY_VERSION, __version__
from svbench.baselines.loader import BaselineDB
from svbench.baselines.resolver import (
    match_cpu,
    match_network,
    match_storage,
    primary_link_speed,
)
from svbench.baselines.schema import BaselineClass, BaselineMetric
from svbench.config import RunConfig
from svbench.logging_utils import get_logger
from svbench.models import (
    BaselineMatch,
    BenchmarkResult,
    Category,
    EnvironmentInfo,
    HardwareInfo,
    HealthStatus,
    Metric,
    MetricScore,
    Penalty,
    ScoreResult,
    SubScore,
)
from svbench.utils.stats import percentile

_LOG = get_logger(__name__)

HEADROOM = 1.25
CATEGORY_ORDER: tuple[Category, ...] = ("cpu", "memory", "storage", "network", "system")
PERFORMANCE_CATEGORIES = {"cpu", "memory", "storage", "network"}
SYSTEM_FACTOR_WEIGHTS = {
    "governor": 0.35,
    "turbo": 0.15,
    "background_load": 0.25,
    "cpu_steal": 0.15,
    "memory_headroom": 0.10,
}


@dataclass
class _PreparedMetric:
    metric: Metric
    baseline: BaselineMetric
    expected: float
    p5: float
    p95: float
    low: bool
    floor: float | None
    weight: float
    confidence: float
    variance_capped: bool
    note: str


@dataclass
class _Category:
    category: Category
    score: float = 0.0
    coverage: float = 0.0
    expected_metrics: int = 0
    metrics: list[_PreparedMetric] = field(default_factory=list)
    metric_scores: list[MetricScore] = field(default_factory=list)
    match: BaselineMatch | None = None
    note: str = ""
    fixed_score: float | None = None
    variance_quality: float = 0.0
    cap: float | None = None


def _clamp(value: float, low: float = 0.0, high: float = HEADROOM) -> float:
    return max(low, min(high, value))


def _score_higher(measured: float, expected: float, floor: float) -> float:
    if expected <= floor:
        return HEADROOM if measured > expected else 1.0
    return _clamp((measured - floor) / (expected - floor))


def _score_lower(measured: float, expected: float, p95: float) -> tuple[float, str]:
    if expected <= 0:
        ceiling = p95 if p95 > 0 else max(measured, 1.0)
        ratio = _clamp(1.0 - measured / ceiling)
        return ratio, f"zero-expected metric: score=1-measured/{ceiling:g}"
    ratio = _clamp((2.0 * expected - measured) / expected)
    return ratio, "lower-is-better: 0 at 2x expected, 100 at expected"


def _prepare_metric(
    metric: Metric,
    baseline: BaselineMetric,
    match_confidence: float,
    *,
    config: RunConfig,
) -> _PreparedMetric | None:
    if metric.direction != baseline.direction:
        return None
    if metric.unit and baseline.unit and metric.unit != baseline.unit:
        return None
    expected = baseline.expected
    p5 = baseline.p5
    p95 = baseline.p95
    note_parts = [baseline.method] if baseline.method else []
    workers = metric.metadata.get("workers")
    if baseline.per_worker and baseline.workers and isinstance(workers, int | float):
        factor = max(0.05, min(4.0, float(workers) / baseline.workers))
        expected *= factor
        p5 *= factor
        p95 *= factor
        note_parts.append(
            f"expected scaled by {factor:.2f} for {int(workers)} workers vs baseline {baseline.workers}"
        )
    floor = baseline.floor
    if baseline.direction == "higher" and floor is None and expected > 0:
        floor = 0.5 * expected
    low = baseline.direction == "lower"

    variance_capped = False
    weight = baseline.weight if baseline.weight is not None else metric.weight
    if metric.stats.n_used >= 3 and metric.stats.cv > 0.10:
        variance_capped = True
        weight *= max(0.5, 0.10 / metric.stats.cv)
        note_parts.append(
            f"high variance (CV {metric.stats.cv:.1%}): no above-baseline credit and weight reduced"
        )
    confidence = match_confidence
    if metric.stats.n_used < 3:
        confidence *= 0.85 if metric.stats.n_used == 2 else 0.65
    if metric.stats.n_used >= 3 and metric.stats.cv > 0.10:
        confidence *= max(0.40, min(1.0, 0.10 / metric.stats.cv))
    note = "; ".join(part for part in note_parts if part)
    return _PreparedMetric(
        metric=metric,
        baseline=baseline,
        expected=expected,
        p5=p5,
        p95=p95,
        low=low,
        floor=floor,
        weight=max(0.0, weight),
        confidence=max(0.0, min(1.0, confidence)),
        variance_capped=variance_capped,
        note=note,
    )


def _raw_ratio(prepared: _PreparedMetric, measured: float) -> tuple[float, str, float | None]:
    if prepared.low:
        ratio, explanation = _score_lower(measured, prepared.expected, prepared.p95)
        return ratio, explanation, None
    if prepared.expected <= 0:
        return 0.0, "invalid baseline expected 0 for higher-is-better", None
    floor = prepared.floor if prepared.floor is not None else 0.5 * prepared.expected
    return _score_higher(measured, prepared.expected, floor), "floor=0.5*expected", floor


def _metric_score(prepared: _PreparedMetric, measured: float) -> MetricScore:
    ratio, explanation, floor = _raw_ratio(prepared, measured)
    raw = ratio * 100.0
    if prepared.variance_capped:
        raw = min(raw, 100.0)
    return MetricScore(
        key=prepared.metric.key,
        name=prepared.metric.name,
        category=prepared.metric.category,
        unit=prepared.metric.unit,
        measured=measured,
        expected=prepared.expected,
        p5=prepared.p5,
        p95=prepared.p95,
        direction=prepared.baseline.direction,
        ratio=round(ratio, 4),
        score=round(min(100.0, raw), 2),
        raw_score=round(raw, 2),
        weight=prepared.weight,
        effective_weight=prepared.weight,
        cv=prepared.metric.stats.cv,
        confidence=round(prepared.confidence, 3),
        note=prepared.note,
        floor=floor,
        source="baseline",
        variance_capped=prepared.variance_capped,
    )


def _category_score(scores: list[MetricScore]) -> float:
    total_weight = sum(ms.effective_weight for ms in scores if ms.effective_weight > 0)
    if total_weight <= 0:
        return 0.0
    weighted = sum(ms.raw_score * ms.effective_weight for ms in scores if ms.effective_weight > 0)
    return round(min(100.0, weighted / total_weight), 2)


def _match_system() -> BaselineMatch:
    return BaselineMatch(
        kind="system",
        class_id="efficiency-rubric-v1",
        class_name="Documented efficiency rubric",
        exact=True,
        confidence=1.0,
        confidence_label="High",
        matched_on=["measured governor", "turbo state", "load", "steal", "memory headroom"],
        baseline_version="rubric-1",
        provenance="docs/scoring.md (efficiency rubric)",
    )


def _system_category(
    hardware: HardwareInfo,
    environment: EnvironmentInfo,
    config: RunConfig,
    results: Sequence[BenchmarkResult],
) -> _Category:
    cpu = hardware.cpu
    factors: list[tuple[str, str, float, str]] = []
    governor_raw = (cpu.governor or "").lower()
    governors = {g.strip() for g in governor_raw.split(",") if g.strip()}
    if governors:
        if governors <= {"performance"}:
            g_score = 100.0
        elif "performance" in governors:
            g_score = 90.0
        elif governors & {"schedutil"}:
            g_score = 75.0
        elif governors & {"ondemand", "conservative"}:
            g_score = 65.0
        elif "powersave" in governors:
            g_score = 30.0
        else:
            g_score = 50.0
        factors.append(
            (
                "governor",
                f"CPU governor is {', '.join(sorted(governors))}",
                g_score,
                "performance governor keeps frequency scaling decisions out of the measurement",
            )
        )
    elif hardware.virtualization.is_virtualized:
        factors.append(
            (
                "governor",
                "CPU governor is not exposed inside the VM/container and is host-controlled",
                90.0,
                "guest-visible performance is inherited from the host; a missing guest cpufreq policy "
                "is not a guest configuration defect",
            )
        )
    else:
        factors.append(
            ("governor", "CPU governor unavailable", 50.0, "could not read cpufreq policy")
        )
    turbo_score: float
    if config.turbo == "off":
        turbo_score = 100.0
        turbo_note = (
            "turbo was explicitly disabled for this run, so the benchmark condition is intentional"
        )
    elif cpu.turbo_enabled is True:
        turbo_score = 100.0
        turbo_note = "turbo/boost is enabled"
    elif cpu.turbo_enabled is False:
        turbo_score = 20.0
        turbo_note = "turbo/boost is disabled unexpectedly"
    elif hardware.virtualization.is_virtualized:
        turbo_score = 85.0
        turbo_note = "turbo/boost is not exposed inside the VM; host-controlled"
    else:
        turbo_score = 75.0
        turbo_note = "turbo state could not be read"
    factors.append(
        (
            "turbo",
            turbo_note,
            turbo_score,
            "matched baselines assume the vendor's default boost behaviour",
        )
    )
    load = hardware.os.loadavg
    observed_loads: list[float] = [load[0]] if load else []
    for result in results:
        for key in ("load_before", "load_after"):
            value = result.metadata.get(key)
            if isinstance(value, list | tuple) and value and isinstance(value[0], int | float):
                observed_loads.append(float(value[0]))
    effective_cores = environment.effective_cores or hardware.cpu.logical_threads
    if observed_loads and effective_cores:
        peak_load = max(observed_loads)
        ratio = peak_load / max(1, effective_cores)
        load_score = max(0.0, min(100.0, 100.0 * (1.0 - ratio / 0.5)))
        factors.append(
            (
                "background_load",
                f"peak observed 1-minute load {peak_load:.2f} across {effective_cores} effective CPUs ({ratio:.0%})",
                round(load_score, 2),
                "background work steals cache, memory bandwidth and scheduler time",
            )
        )
    system_result = next((r for r in results if r.category == "system"), None)
    steal = None
    if system_result:
        raw_steal = system_result.metadata.get("cpu_steal_pct")
        if isinstance(raw_steal, int | float):
            steal = float(raw_steal)
    if steal is not None:
        if steal <= 0.5:
            steal_score = 100.0
        elif steal <= 2.0:
            steal_score = 85.0
        elif steal <= 5.0:
            steal_score = 55.0
        elif steal <= 10.0:
            steal_score = 25.0
        else:
            steal_score = 0.0
        factors.append(
            (
                "cpu_steal",
                f"hypervisor CPU steal {steal:.2f}%",
                steal_score,
                "steal time is CPU time the hypervisor gave to other tenants",
            )
        )
    elif not hardware.virtualization.is_virtualized:
        factors.append(
            (
                "cpu_steal",
                "bare metal; no hypervisor steal possible",
                100.0,
                "no hypervisor layer was detected",
            )
        )
    if hardware.memory.total_gib and hardware.memory.available_gib:
        ratio = hardware.memory.available_gib / hardware.memory.total_gib
        if ratio >= 0.20:
            mem_score = 100.0
        else:
            mem_score = max(0.0, min(100.0, (ratio - 0.05) / 0.15 * 100.0))
        factors.append(
            (
                "memory_headroom",
                f"{ratio:.1%} memory available",
                round(mem_score, 2),
                "low free memory increases reclaim pressure during benchmarks",
            )
        )
    total_weights = sum(SYSTEM_FACTOR_WEIGHTS[key] for key, _n, _s, _e in factors)
    if total_weights <= 0:
        total_weights = 1.0
    score = sum(SYSTEM_FACTOR_WEIGHTS[key] * s for key, _n, s, _e in factors) / total_weights
    metric_scores: list[MetricScore] = []
    for key, name, factor_score, explanation in factors:
        weight = SYSTEM_FACTOR_WEIGHTS[key]
        metric_scores.append(
            MetricScore(
                key=f"sys.efficiency.{key}",
                name=name,
                category="system",
                unit="score",
                measured=factor_score,
                expected=100.0,
                p5=50.0,
                p95=100.0,
                direction="higher",
                ratio=round(factor_score / 100.0, 3),
                score=round(factor_score, 2),
                raw_score=round(factor_score, 2),
                weight=weight,
                effective_weight=weight,
                cv=0.0,
                confidence=0.95,
                note=explanation,
                source="efficiency-rubric",
            )
        )
    return _Category(
        category="system",
        score=round(score, 2),
        coverage=round(total_weights / sum(SYSTEM_FACTOR_WEIGHTS.values()), 3),
        expected_metrics=5,
        metric_scores=metric_scores,
        match=_match_system(),
        note="Documented efficiency rubric over measured host state; not a synthetic performance benchmark.",
        fixed_score=round(score, 2),
        variance_quality=1.0,
    )


class ScoreEngine:
    def __init__(self, db: BaselineDB, config: RunConfig) -> None:
        self.db = db
        self.config = config

    def score(
        self,
        hardware: HardwareInfo,
        environment: EnvironmentInfo,
        results: Sequence[BenchmarkResult],
    ) -> ScoreResult:
        matches: dict[str, BaselineMatch] = {}
        categories: dict[Category, _Category] = {}
        warnings: list[str] = []

        cpu_class: BaselineClass | None = None
        if any(r.category == "cpu" for r in results):
            cpu_class, cpu_match = match_cpu(self.db, hardware, self.config.baseline_min_confidence)
            matches["cpu"] = cpu_match
            if cpu_class:
                cpu_category = self._score_category(
                    "cpu", "cpu", cpu_class, cpu_match, results, warnings
                )
                if cpu_category.metric_scores:
                    categories["cpu"] = cpu_category
                else:
                    warnings.append("CPU benchmark produced no metrics covered by the baseline")
                memory_match = replace(
                    cpu_match,
                    kind="memory",
                    notes=[
                        *cpu_match.notes,
                        "memory metrics share the platform baseline class with the CPU",
                    ],
                )
                matches["memory"] = memory_match
                memory_category = self._score_category(
                    "memory", "memory", cpu_class, memory_match, results, warnings
                )
                if memory_category.metric_scores:
                    categories["memory"] = memory_category
            else:
                warnings.append(
                    "CPU baseline match was below the confidence threshold; CPU/memory are unscored"
                )
        elif any(r.category == "memory" for r in results):
            cpu_class, cpu_match = match_cpu(self.db, hardware, self.config.baseline_min_confidence)
            matches["memory"] = replace(cpu_match, kind="memory")
            if cpu_class:
                memory_category = self._score_category(
                    "memory", "memory", cpu_class, matches["memory"], results, warnings
                )
                if memory_category.metric_scores:
                    categories["memory"] = memory_category

        storage_metrics = [
            m
            for r in results
            if r.category == "storage" and r.status in {"ok", "partial"}
            for m in r.metrics
        ]
        if storage_metrics:
            device_class = next(
                (
                    str(r.metadata.get("device_class"))
                    for r in results
                    if r.category == "storage" and r.metadata.get("device_class")
                ),
                None,
            )
            if device_class is None:
                disk = hardware.primary_disk()
                device_class = disk.device_class if disk else "unspecified"
            storage_class, storage_match = match_storage(
                self.db, device_class, self.config.baseline_min_confidence
            )
            matches["storage"] = storage_match
            if storage_class:
                category = self._score_category(
                    "storage", "storage", storage_class, storage_match, results, warnings
                )
                if category.metric_scores:
                    self._apply_smart_cap(category, hardware, results)
                    categories["storage"] = category
                else:
                    warnings.append("storage benchmark metrics are not covered by the baseline")
            else:
                warnings.append(f"no usable storage baseline for device class {device_class!r}")

        network_metrics = [
            m
            for r in results
            if r.category == "network" and r.status in {"ok", "partial"}
            for m in r.metrics
        ]
        if network_metrics:
            speed = primary_link_speed(hardware)
            network_result = next((r for r in results if r.category == "network"), None)
            if network_result and isinstance(network_result.metadata.get("link_mbps"), int | float):
                speed = int(network_result.metadata["link_mbps"])
            network_class, network_match = match_network(
                self.db, speed, self.config.baseline_min_confidence
            )
            matches["network"] = network_match
            if network_class:
                network_category = self._score_category(
                    "network", "network", network_class, network_match, results, warnings
                )
                if network_category.metric_scores:
                    categories["network"] = network_category
                else:
                    warnings.append(
                        "network metrics were measured but are not covered by the link-speed baseline"
                    )
            else:
                warnings.append(
                    "network baseline could not be matched (unknown link speed or low confidence)"
                )
        else:
            if self.config.iperf_server:
                warnings.append("network benchmark produced no metrics")
            else:
                warnings.append(
                    "network was not tested (no --iperf-server); its weight is renormalized"
                )
        if not storage_metrics:
            warnings.append(
                "storage was not tested or produced no metrics; its weight is renormalized "
                "(see --disk-device / --allow-write guidance)"
            )

        categories["system"] = _system_category(hardware, environment, self.config, results)
        matches["system"] = categories["system"].match or _match_system()

        category_weights = dict(self.db.category_weights)
        present = [c for c in CATEGORY_ORDER if c in categories]
        performance_present = [c for c in present if c in PERFORMANCE_CATEGORIES]
        valid = bool(performance_present)
        total_present_weight = sum(category_weights.get(c, 0.0) for c in present)
        if total_present_weight <= 0:
            total_present_weight = 1.0
        composite_pre = (
            sum(categories[c].score * category_weights.get(c, 0.0) for c in present)
            / total_present_weight
            if present
            else 0.0
        )
        thermal_penalty, thermal_deduction = self._thermal_penalty(results, hardware)
        composite = max(0.0, min(100.0, composite_pre - thermal_penalty))
        if not valid:
            composite = 0.0
            warnings.append(
                "no performance category could be scored against a baseline; the composite is not valid"
            )

        subscores: list[SubScore] = []
        for category_name in CATEGORY_ORDER:
            data = categories.get(category_name)
            if data is None:
                continue
            subscores.append(
                SubScore(
                    category=category_name,
                    score=round(data.score, 2),
                    weight=category_weights.get(category_name, 0.0),
                    coverage=round(data.coverage, 3),
                    metrics_used=len(data.metric_scores),
                    metrics_expected=data.expected_metrics,
                    confidence=round(
                        (sum(ms.confidence for ms in data.metric_scores) / len(data.metric_scores))
                        if data.metric_scores
                        else 0.0,
                        3,
                    ),
                    note=data.note,
                )
            )

        deductions: list[Penalty] = []
        deductions.extend(self._metric_deductions(categories))
        if thermal_deduction:
            deductions.append(thermal_deduction)
        deductions.extend(
            self._embedded_deductions(categories, category_weights, total_present_weight)
        )

        coverage_global = (
            sum(categories[c].coverage * category_weights.get(c, 0.0) for c in present)
            / sum(category_weights.values())
            if present
            else 0.0
        )
        match_quality = (
            sum(
                (matches[c].confidence if c in matches else 0.0) * category_weights.get(c, 0.0)
                for c in present
            )
            / total_present_weight
            if present
            else 0.0
        )
        variance_quality = (
            sum(categories[c].variance_quality * category_weights.get(c, 0.0) for c in present)
            / total_present_weight
            if present
            else 0.0
        )
        sample_quality = self._sample_quality(categories, category_weights, present)
        confidence_score = max(
            0.0,
            min(
                1.0,
                0.35 * match_quality
                + 0.25 * coverage_global
                + 0.20 * variance_quality
                + 0.20 * sample_quality
                - (0.10 if thermal_penalty > 0 else 0.0),
            ),
        )
        ci_low, ci_high = self._confidence_interval(
            categories,
            category_weights,
            present,
            thermal_penalty,
            valid,
            match_quality,
            coverage_global,
            sample_quality,
        )
        width = ci_high - ci_low
        if confidence_score >= 0.72 and width <= 8 and valid:
            confidence_label = "High"
        elif confidence_score >= 0.48 and width <= 16 and valid:
            confidence_label = "Medium"
        else:
            confidence_label = "Low"

        virtualization_tax: float | None = None
        if (
            hardware.virtualization.is_virtualized
            and "cpu" in categories
            and matches.get("cpu", BaselineMatch(kind="cpu")).virtualization_mismatch
        ):
            weighted_ratio = 0.0
            weight_sum = 0.0
            for category_name in ("cpu", "memory", "storage"):
                data = categories.get(category_name)
                if data is None:
                    continue
                for ms in data.metric_scores:
                    if ms.effective_weight <= 0:
                        continue
                    weighted_ratio += min(1.0, ms.raw_score / 100.0) * ms.effective_weight
                    weight_sum += ms.effective_weight
            if weight_sum:
                virtualization_tax = round(max(0.0, (1.0 - weighted_ratio / weight_sum) * 100.0), 1)

        recommendations = self._recommendations(hardware, results, categories, warnings)
        explanation = self._explain(
            composite, categories, present, category_weights, coverage_global, thermal_penalty
        )
        metric_scores = [ms for data in categories.values() for ms in data.metric_scores]
        return ScoreResult(
            composite=round(composite, 2),
            composite_ci_low=round(max(0.0, ci_low), 2),
            composite_ci_high=round(min(100.0, ci_high), 2),
            confidence=confidence_label,
            confidence_score=round(confidence_score, 3),
            subscores=subscores,
            metric_scores=metric_scores,
            penalties=[d for d in deductions if d.code == "thermal_throttling" and d.points > 0],
            deductions=deductions,
            baseline_matches=matches,
            weights=category_weights,
            coverage=round(coverage_global, 3),
            virtualization_tax=virtualization_tax if valid else None,
            valid=valid,
            explanation=explanation,
            recommendations=recommendations,
            methodology_version=METHODOLOGY_VERSION,
            score_engine_version=__version__,
            warnings=warnings,
        )

    def _score_category(
        self,
        category: Category,
        baseline_category: str,
        cls: BaselineClass,
        match: BaselineMatch,
        results: Sequence[BenchmarkResult],
        warnings: list[str],
    ) -> _Category:
        metrics = [
            metric
            for result in results
            if result.category == category and result.status in {"ok", "partial"}
            for metric in result.metrics
            if metric.scored and metric.category == category and metric.weight > 0
        ]
        expected_metrics = [
            (key, bm)
            for key, bm in cls.metrics.items()
            if self._category_of_key(key) == baseline_category
        ]
        prepared: list[_PreparedMetric] = []
        scores: list[MetricScore] = []
        variance_values: list[float] = []
        for metric in metrics:
            baseline = cls.metrics.get(metric.key)
            if baseline is None:
                warnings.append(
                    f"{metric.key} has no baseline entry in class {cls.id}; excluded from score"
                )
                continue
            item = _prepare_metric(metric, baseline, match.confidence, config=self.config)
            if item is None:
                warnings.append(
                    f"{metric.key} direction/unit does not match baseline; excluded from score"
                )
                continue
            prepared.append(item)
            score = _metric_score(item, metric.value)
            scores.append(score)
            if metric.stats.n_used >= 3:
                variance_values.append(
                    1.0
                    if metric.stats.cv <= 0.05
                    else 0.7
                    if metric.stats.cv <= 0.10
                    else 0.4
                    if metric.stats.cv <= 0.25
                    else 0.2
                )
        coverage = len(scores) / max(1, len(expected_metrics)) if expected_metrics else 0.0
        coverage = min(1.0, coverage)
        score_value = _category_score(scores) if scores else 0.0
        note = ""
        if not scores:
            note = "no metrics in this category could be scored against the baseline"
        elif coverage < 0.99:
            note = f"{len(scores)} of {len(expected_metrics)} baseline metrics covered"
        return _Category(
            category=category,
            score=score_value,
            coverage=round(coverage, 3),
            expected_metrics=len(expected_metrics),
            metrics=prepared,
            metric_scores=scores,
            match=match,
            note=note,
            variance_quality=round(sum(variance_values) / len(variance_values), 3)
            if variance_values
            else 0.5,
        )

    @staticmethod
    def _category_of_key(key: str) -> str:
        if key.startswith("cpu."):
            return "cpu"
        if key.startswith("mem."):
            return "memory"
        if key.startswith("disk."):
            return "storage"
        if key.startswith("net."):
            return "network"
        return "system"

    def _apply_smart_cap(
        self, category: _Category, hardware: HardwareInfo, results: Sequence[BenchmarkResult]
    ) -> None:
        device_name = next(
            (
                str(r.metadata.get("device_name"))
                for r in results
                if r.category == "storage" and r.metadata.get("device_name")
            ),
            None,
        )
        device = next((d for d in hardware.storage if d.name == device_name), None)
        if device and device.smart.status == HealthStatus.FAILING:
            category.cap = 40.0
            if category.score > 40:
                category.note = f"SMART health is failing; storage sub-score capped at 40 (was {category.score:.1f})"
                category.score = 40.0
            else:
                category.note = "SMART health is failing; storage score is already below the 40 cap"

    def _thermal_penalty(
        self, results: Sequence[BenchmarkResult], hardware: HardwareInfo
    ) -> tuple[float, Penalty | None]:
        events = 0
        peak: float | None = None
        sources = 0
        for result in results:
            thermal = result.metadata.get("thermal")
            if not isinstance(thermal, dict):
                continue
            sources += 1
            for key in ("thermal_throttle_events_delta", "package_throttle_events_delta"):
                value = thermal.get(key)
                if isinstance(value, int | float) and value > 0:
                    events += int(value)
            for key in ("peak_package_c", "peak_core_c"):
                value = thermal.get(key)
                if isinstance(value, int | float):
                    peak = float(value) if peak is None else max(peak, float(value))
        if sources == 0:
            return 0.0, None
        critical = hardware.thermal.critical_temp_c
        temp_component = 0.0
        if peak is not None:
            threshold = (critical - 10.0) if critical else 90.0
            if peak > threshold:
                temp_component = min(5.0, (peak - threshold) / 2.0)
        event_component = min(12.0, 3.0 * math.log2(1.0 + events) + 2.0) if events > 0 else 0.0
        points = min(15.0, event_component + temp_component)
        if points <= 0:
            return 0.0, None
        if peak is not None:
            explanation = (
                f"Thermal throttling reduced the score by {points:.1f} points: "
                f"{events} throttling events and a peak temperature of {peak:.1f} C."
            )
        else:
            explanation = (
                f"Thermal throttling reduced the score by {points:.1f} points: "
                f"{events} throttling events."
            )
        explanation += (
            f" The critical temperature is {critical:.0f} C; improve airflow, heatsink contact or power limits."
            if critical
            else " Improve airflow or power limits."
        )
        return round(points, 2), Penalty(
            code="thermal_throttling",
            category="system",
            points=round(points, 2),
            explanation=explanation,
            evidence=f"events={events}, peak_c={peak}, critical_c={critical}",
            confidence="High" if events > 0 else "Medium",
        )

    def _metric_deductions(self, categories: Mapping[Category, _Category]) -> list[Penalty]:
        entries: list[tuple[float, MetricScore]] = []
        for data in categories.values():
            for ms in data.metric_scores:
                if ms.source == "efficiency-rubric":
                    continue
                if ms.score < 80:
                    severity = (100 - ms.score) * max(0.01, ms.effective_weight)
                    entries.append((severity, ms))
        entries.sort(key=lambda item: item[0], reverse=True)
        deductions: list[Penalty] = []
        for _severity, ms in entries[:8]:
            direction = "below" if ms.measured < ms.expected else "above"
            deductions.append(
                Penalty(
                    code="metric_shortfall",
                    category=ms.category,
                    points=0.0,
                    explanation=(
                        f"{ms.name} measured {ms.measured:.3g} {ms.unit}, {direction} the expected "
                        f"{ms.expected:.3g} (p5-p95 {ms.p5:.3g}-{ms.p95:.3g}); metric score {ms.score:.0f}/100."
                    ),
                    evidence=f"{ms.key}; CV {ms.cv:.1%}",
                    confidence="High"
                    if ms.confidence >= 0.8
                    else "Medium"
                    if ms.confidence >= 0.5
                    else "Low",
                )
            )
        return deductions

    def _embedded_deductions(
        self,
        categories: Mapping[Category, _Category],
        weights: Mapping[str, float],
        present_weight: float,
    ) -> list[Penalty]:
        deductions: list[Penalty] = []
        system = categories.get("system")
        if system:
            system_share = weights.get("system", 0.0) / max(1e-9, present_weight)
            for ms in system.metric_scores:
                if ms.score < 100:
                    points = (
                        (100.0 - ms.score)
                        * ms.weight
                        * system_share
                        / max(1e-9, sum(SYSTEM_FACTOR_WEIGHTS.values()))
                    )
                    deductions.append(
                        Penalty(
                            code=f"efficiency_{ms.key.rsplit('.', 1)[-1]}",
                            category="system",
                            points=round(points, 2),
                            explanation=(
                                f"{ms.name} scored {ms.score:.0f}/100 on the efficiency rubric "
                                f"(embedded in the system sub-score, approximately {points:.1f} composite points)."
                            ),
                            evidence=ms.note,
                            confidence="High",
                        )
                    )
        storage = categories.get("storage")
        if storage and "SMART health is failing" in storage.note:
            deductions.append(
                Penalty(
                    code="smart_health_cap",
                    category="storage",
                    points=0.0,
                    explanation=storage.note
                    + "; replace the device before trusting performance results.",
                    evidence="smartctl health status",
                    confidence="High",
                )
            )
        for data in categories.values():
            for ms in data.metric_scores:
                if ms.variance_capped:
                    deductions.append(
                        Penalty(
                            code="high_variance",
                            category=ms.category,
                            points=0.0,
                            explanation=(
                                f"{ms.name} variance was {ms.cv:.1%}; above-baseline credit was capped "
                                "and the metric weight/confidence reduced."
                            ),
                            evidence=ms.key,
                            confidence="Medium",
                        )
                    )
        return deductions

    def _sample_quality(
        self,
        categories: Mapping[Category, _Category],
        weights: Mapping[str, float],
        present: Sequence[Category],
    ) -> float:
        total = 0.0
        weight_sum = 0.0
        for category in present:
            if category not in categories:
                continue
            data = categories[category]
            if category == "system":
                continue
            for prepared in data.metrics:
                if prepared.weight <= 0:
                    continue
                n_used = prepared.metric.stats.n_used
                quality = 1.0 if n_used >= 3 else 0.6 if n_used == 2 else 0.3
                total += quality * prepared.weight
                weight_sum += prepared.weight
        return round(min(1.0, total / weight_sum), 3) if weight_sum else 0.5

    def _confidence_interval(
        self,
        categories: Mapping[Category, _Category],
        weights: Mapping[str, float],
        present: Sequence[Category],
        thermal_penalty: float,
        valid: bool,
        match_quality: float,
        coverage: float,
        sample_quality: float,
    ) -> tuple[float, float]:
        if not valid or not present:
            return 0.0, 0.0
        rng = random.Random(self.config.seed)
        draws: list[float] = []
        total_weight = sum(weights.get(c, 0.0) for c in present) or 1.0
        for _ in range(1500):
            category_scores: dict[str, float] = {}
            for category in present:
                data = categories[category]
                if category == "system" or data.fixed_score is not None:
                    category_scores[category] = data.score
                    continue
                weighted = 0.0
                weight_sum = 0.0
                for prepared in data.metrics:
                    if prepared.weight <= 0:
                        continue
                    samples = prepared.metric.samples
                    if len(samples) >= 2:
                        measured = float(rng.choice(samples))
                    else:
                        measured = prepared.metric.value
                    ratio, _explanation, _floor = _raw_ratio(prepared, measured)
                    raw = ratio * 100.0
                    if prepared.variance_capped:
                        raw = min(raw, 100.0)
                    weighted += raw * prepared.weight
                    weight_sum += prepared.weight
                category_scores[category] = min(100.0, weighted / weight_sum) if weight_sum else 0.0
                if data.cap is not None:
                    category_scores[category] = min(category_scores[category], data.cap)
            composite = (
                sum(category_scores[c] * weights.get(c, 0.0) for c in present) / total_weight
                - thermal_penalty
            )
            draws.append(max(0.0, min(100.0, composite)))
        low = percentile(draws, 2.5)
        high = percentile(draws, 97.5)
        # Uncertainty from baseline class matching and missing coverage is not
        # visible in repeated-run variance, so widen the interval explicitly.
        extra = (1.0 - match_quality) * 8.0 + (1.0 - coverage) * 5.0 + (1.0 - sample_quality) * 2.0
        return max(0.0, low - extra), min(100.0, high + extra)

    def _recommendations(
        self,
        hardware: HardwareInfo,
        results: Sequence[BenchmarkResult],
        categories: Mapping[Category, _Category],
        warnings: Sequence[str],
    ) -> list[str]:
        recs: list[str] = []
        if hardware.cpu.governor and "performance" not in hardware.cpu.governor.split(","):
            recs.append(
                f"Set the CPU governor to performance (currently {hardware.cpu.governor}) and rerun. "
                "This is already reflected in the system efficiency sub-score."
            )
        if hardware.cpu.turbo_enabled is False and self.config.turbo != "off":
            recs.append(
                "Turbo/boost is disabled. Enable it in firmware/OS unless you intentionally need a fixed clock."
            )
        if self._thermal_penalty(results, hardware)[0] > 0:
            recs.append(
                "Thermal throttling occurred during the run; investigate cooling, airflow and power caps."
            )
        if hardware.virtualization.is_virtualized:
            recs.append(
                "This is a virtualized/container environment; compare scores only with the same virtualization "
                "and cgroup limits. The virtualization shortfall is reported separately, not deducted."
            )
        if "storage" not in categories:
            recs.append(
                "Storage was not scored: supply --disk-device for read-only raw tests or "
                "--allow-write --disk-dir for a safe temporary write test."
            )
        elif categories["storage"].coverage < 0.8:
            recs.append(
                "Storage coverage is partial (read-only or missing workloads). Run with --allow-write "
                "on a scratch filesystem for write/latency coverage."
            )
        if "network" not in categories:
            recs.append(
                "Network was not scored. Run --only network --iperf-server HOST (and --iperf-udp) "
                "against a controlled endpoint."
            )
        for category in ("cpu", "memory", "storage", "network"):
            data = categories.get(category)
            if data and any(ms.score < 60 for ms in data.metric_scores):
                label = {
                    "cpu": "CPU",
                    "memory": "Memory",
                    "storage": "Storage",
                    "network": "Network",
                }.get(category, category)
                recs.append(
                    f"{label} has metrics below 60/100. Inspect the lowest-scoring rows and "
                    "check BIOS, NUMA, cooling, filesystem and network path before replacing hardware."
                )
        for warning in warnings:
            if "below the confidence threshold" in warning:
                recs.append(
                    "Add a local baseline with `svbench baseline add` or --baseline-file to improve matching "
                    "for this hardware class."
                )
        for result in results:
            if result.category == "storage":
                direct = result.metadata.get("direct_io")
                if direct is False:
                    recs.append(
                        "fio fell back to buffered I/O because O_DIRECT failed; storage numbers are not "
                        "directly comparable to the direct-I/O baseline."
                    )
            for warning in result.warnings:
                if "only once" in warning or "fewer than 3" in warning:
                    recs.append("Increase --runs to at least 3 for stable confidence intervals.")
                    break
        seen: set[str] = set()
        unique: list[str] = []
        for rec in recs:
            if rec not in seen:
                seen.add(rec)
                unique.append(rec)
        return unique[:10]

    @staticmethod
    def _explain(
        composite: float,
        categories: Mapping[Category, _Category],
        present: Sequence[Category],
        weights: Mapping[str, float],
        coverage: float,
        thermal_penalty: float,
    ) -> str:
        pieces = [
            f"{category} {categories[category].score:.1f} (weight {weights.get(category, 0):.0%})"
            for category in present
        ]
        text = (
            f"Composite {composite:.1f}/100 from "
            + ", ".join(pieces)
            + f"; baseline coverage {coverage:.0%}."
        )
        if thermal_penalty:
            text += f" A {thermal_penalty:.1f}-point thermal deduction was applied."
        text += " Weights are renormalized over categories that could be scored."
        return text
