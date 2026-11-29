from __future__ import annotations

import math

import pytest

from svbench.utils.stats import (
    bootstrap_ci,
    coefficient_of_variation,
    median,
    percentile,
    remove_outliers,
    summarize,
)


def test_percentile_linear_interpolation() -> None:
    values = [1, 2, 3, 4]
    assert percentile(values, 0) == 1
    assert percentile(values, 50) == 2.5
    assert percentile(values, 100) == 4
    assert percentile(values, 25) == pytest.approx(1.75)


def test_median_even_odd() -> None:
    assert median([3, 1, 2]) == 2
    assert median([4, 1, 3, 2]) == 2.5
    assert median([]) == 0


def test_summarize_and_iqr_outlier() -> None:
    stats = summarize([10, 10, 10, 10, 10, 10, 1000])
    assert stats.n_input == 7
    assert stats.n_used == 6
    assert stats.outliers_removed == 1
    assert stats.median == 10
    assert stats.cv == 0
    assert stats.insufficient_samples is False


def test_small_sample_keeps_everything() -> None:
    kept, rejected = remove_outliers([1, 1000], method="iqr")
    assert kept == [1, 1000]
    assert rejected == []


def test_mad_method_handles_degenerate_iqr() -> None:
    kept, rejected = remove_outliers([5, 5, 5, 5, 5000], method="mad")
    assert 5000 not in kept
    assert 5000 in rejected


def test_cv_and_ddof() -> None:
    assert coefficient_of_variation([10, 10, 10]) == 0
    assert coefficient_of_variation([10, 10, 10, 12]) > 0


def test_empty_and_single_samples() -> None:
    assert summarize([]).n_input == 0
    single = summarize([42])
    assert single.median == 42
    assert single.insufficient_samples is True
    assert single.stddev == 0


def test_non_finite_rejected() -> None:
    with pytest.raises(ValueError):
        summarize([1, math.nan])


def test_bootstrap_ci_is_deterministic_and_ordered() -> None:
    values = [10, 11, 9, 10.5, 9.5, 10.1]
    first = bootstrap_ci(values, iterations=300)
    second = bootstrap_ci(values, iterations=300)
    assert first == second
    assert first[0] <= median(values) <= first[1]
