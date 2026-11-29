"""Robust statistics used for every measurement in svbench.

Design choices
--------------
* All summary statistics are computed on the *used* samples after deterministic
  outlier removal (Tukey IQR by default; MAD for tiny/IQR-degenerate sets).
* Percentiles use linear interpolation (Hyndman-Fan type 7), the same definition
  used by numpy's default and most monitoring systems.
* The coefficient of variation (CV) uses the sample standard deviation
  (``ddof=1``).  With fewer than two samples CV is reported as ``0.0`` and the
  result carries an "insufficient samples" note at a higher layer.
* Bootstrap helpers use a fixed seed by default so reruns of the scorer on the
  same JSON produce identical confidence intervals.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field


def mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values) if values else 0.0


def stdev(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    avg = mean(values)
    variance = math.fsum((v - avg) ** 2 for v in values) / (len(values) - 1)
    return math.sqrt(max(0.0, variance))


def median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def percentile(values: Sequence[float], p: float) -> float:
    """Linear-interpolated percentile; ``p`` is in [0, 100]."""
    if not values:
        return 0.0
    if not 0 <= p <= 100:
        raise ValueError("percentile must be between 0 and 100")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (p / 100.0) * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[lower]
    fraction = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def median_absolute_deviation(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    med = median(values)
    return median([abs(v - med) for v in values])


def coefficient_of_variation(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    avg = mean(values)
    if avg == 0:
        return 0.0
    return stdev(values) / abs(avg)


def standard_error(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    return stdev(values) / math.sqrt(len(values))


def iqr_bounds(values: Sequence[float], k: float = 1.5) -> tuple[float, float]:
    q1 = percentile(values, 25)
    q3 = percentile(values, 75)
    iqr = q3 - q1
    return q1 - k * iqr, q3 + k * iqr


def remove_outliers(
    values: Sequence[float],
    method: str = "iqr",
    *,
    k: float = 1.5,
    mad_threshold: float = 3.5,
) -> tuple[list[float], list[float]]:
    """Return ``(kept, rejected)`` without mutating the input.

    ``method`` may be ``iqr``, ``mad`` or ``none``.  With fewer than four
    samples no removal is attempted: robust bounds are unreliable and removing
    data from a tiny sample would hide real variance.
    """
    samples = [float(v) for v in values]
    if method == "none" or len(samples) < 4:
        return samples, []
    if method not in {"iqr", "mad"}:
        raise ValueError(f"unknown outlier method: {method}")

    if method == "iqr":
        low, high = iqr_bounds(samples, k)
        if low == high:
            # Degenerate IQR (e.g. mostly identical values); fall back to MAD.
            method = "mad"

    if method == "mad":
        med = median(samples)
        mad = median_absolute_deviation(samples)
        if mad == 0:
            # All identical except possibly a tiny number of extremes. Use a
            # relative guard so a single wild sample cannot dominate the median.
            scale = max(abs(med) * 1e-6, 1e-12)
            low, high = med - mad_threshold * scale, med + mad_threshold * scale
        else:
            scaled = 1.4826 * mad
            low, high = med - mad_threshold * scaled, med + mad_threshold * scaled

    kept = [v for v in samples if low <= v <= high]
    rejected = [v for v in samples if not (low <= v <= high)]
    if not kept:
        # Never return an empty measurement; keep the closest sample.
        closest = min(samples, key=lambda v: abs(v - median(samples)))
        return [closest], [v for v in samples if v is not closest]
    return kept, rejected


@dataclass(frozen=True)
class SampleStats:
    """Immutable summary of one metric's measured samples."""

    n_input: int
    n_used: int
    median: float
    mean: float
    stddev: float
    cv: float
    minimum: float
    maximum: float
    p50: float
    p95: float
    p99: float
    mad: float
    sem: float
    outliers_removed: int = 0
    iqr_low: float = 0.0
    iqr_high: float = 0.0
    insufficient_samples: bool = False

    @classmethod
    def empty(cls) -> SampleStats:
        return cls(0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, 0.0, True)

    def to_dict(self) -> dict[str, float | int | bool]:
        return {
            "n_input": self.n_input,
            "n_used": self.n_used,
            "median": self.median,
            "mean": self.mean,
            "stddev": self.stddev,
            "cv": self.cv,
            "min": self.minimum,
            "max": self.maximum,
            "p50": self.p50,
            "p95": self.p95,
            "p99": self.p99,
            "mad": self.mad,
            "sem": self.sem,
            "outliers_removed": self.outliers_removed,
            "iqr_low": self.iqr_low,
            "iqr_high": self.iqr_high,
            "insufficient_samples": self.insufficient_samples,
        }


def summarize(
    samples: Iterable[float],
    *,
    outlier_method: str = "iqr",
    iqr_k: float = 1.5,
    mad_threshold: float = 3.5,
) -> SampleStats:
    """Summarize samples with outlier rejection and robust statistics."""
    raw = [float(v) for v in samples]
    if not raw:
        return SampleStats.empty()
    for value in raw:
        if not math.isfinite(value):
            raise ValueError("samples must be finite numbers")

    kept, rejected = remove_outliers(
        raw, method=outlier_method, k=iqr_k, mad_threshold=mad_threshold
    )
    kept_sorted = sorted(kept)
    iqr_low, iqr_high = iqr_bounds(kept_sorted)
    return SampleStats(
        n_input=len(raw),
        n_used=len(kept_sorted),
        median=median(kept_sorted),
        mean=mean(kept_sorted),
        stddev=stdev(kept_sorted),
        cv=coefficient_of_variation(kept_sorted),
        minimum=kept_sorted[0],
        maximum=kept_sorted[-1],
        p50=percentile(kept_sorted, 50),
        p95=percentile(kept_sorted, 95),
        p99=percentile(kept_sorted, 99),
        mad=median_absolute_deviation(kept_sorted),
        sem=standard_error(kept_sorted),
        outliers_removed=len(rejected),
        iqr_low=iqr_low,
        iqr_high=iqr_high,
        insufficient_samples=len(kept_sorted) < 3,
    )


def bootstrap_ci(
    values: Sequence[float],
    statistic: str = "median",
    *,
    iterations: int = 2000,
    confidence: float = 0.95,
    seed: int = 0x5B3E,
) -> tuple[float, float]:
    """Percentile bootstrap confidence interval for a statistic.

    Returns ``(0, 0)`` for an empty input.  A single sample yields a degenerate
    interval, which callers should treat as low confidence.
    """
    if not values:
        return 0.0, 0.0
    if len(values) == 1:
        return float(values[0]), float(values[0])
    rng = random.Random(seed)
    fn = median if statistic == "median" else mean
    n = len(values)
    draws = [fn([values[rng.randrange(n)] for _ in range(n)]) for _ in range(iterations)]
    alpha = (1.0 - confidence) / 2.0
    return percentile(draws, alpha * 100), percentile(draws, (1 - alpha) * 100)


@dataclass
class OnlineStats:
    """Small helper for streaming measurements (thermals, per-op timings)."""

    values: list[float] = field(default_factory=list)

    def add(self, value: float) -> None:
        if math.isfinite(value):
            self.values.append(float(value))

    def summary(self) -> SampleStats:
        return summarize(self.values)
