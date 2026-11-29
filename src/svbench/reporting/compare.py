"""Compare two svbench result JSON documents."""

from __future__ import annotations

from typing import Any


def _get(data: Any, *path: str, default: Any = None) -> Any:
    current = data
    for key in path:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
        if current is None:
            return default
    return current


def _metric_index(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for benchmark in data.get("benchmarks", []) or []:
        for metric in benchmark.get("metrics", []) or []:
            key = metric.get("key")
            if key:
                result[str(key)] = metric
    return result


def _score_index(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("key")): item
        for item in _get(data, "score", "metric_scores", default=[]) or []
    }


def compare_runs(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    score_a = left.get("score") or {}
    score_b = right.get("score") or {}
    composite_a = score_a.get("composite")
    composite_b = score_b.get("composite")
    composite_delta = (
        float(composite_b) - float(composite_a)
        if isinstance(composite_a, int | float) and isinstance(composite_b, int | float)
        else None
    )
    hw_a = left.get("hardware") or {}
    hw_b = right.get("hardware") or {}
    same_hardware = all(
        str(_get(hw_a, *path, default="")) == str(_get(hw_b, *path, default=""))
        for path in (
            ("cpu", "model"),
            ("cpu", "physical_cores"),
            ("cpu", "sockets"),
            ("memory", "total_gib"),
        )
    )
    compatibility_warning = None
    if not same_hardware:
        compatibility_warning = "hardware differs between runs; deltas are descriptive and cannot be attributed to configuration changes"
    elif (
        left.get("hardware_id")
        and right.get("hardware_id")
        and left.get("hardware_id") != right.get("hardware_id")
    ):
        compatibility_warning = (
            "hardware identity hash differs; deltas may include device/firmware changes"
        )

    subs: dict[str, dict[str, float | None]] = {}
    sub_a = {s.get("category"): s for s in score_a.get("subscores", []) or []}
    sub_b = {s.get("category"): s for s in score_b.get("subscores", []) or []}
    for category in ("cpu", "memory", "storage", "network", "system"):
        a = sub_a.get(category)
        b = sub_b.get(category)
        if not a and not b:
            continue
        a_score = a.get("score") if a else None
        b_score = b.get("score") if b else None
        subs[category] = {
            "a": a_score,
            "b": b_score,
            "delta": (float(b_score) - float(a_score))
            if isinstance(a_score, int | float) and isinstance(b_score, int | float)
            else None,
        }

    metrics_a = _metric_index(left)
    metrics_b = _metric_index(right)
    scores_a = _score_index(left)
    scores_b = _score_index(right)
    changes: list[dict[str, Any]] = []
    for key in sorted(set(metrics_a) & set(metrics_b)):
        ma = metrics_a[key]
        mb = metrics_b[key]
        value_a = ma.get("value")
        value_b = mb.get("value")
        if not isinstance(value_a, int | float) or not isinstance(value_b, int | float):
            continue
        pct = ((float(value_b) - float(value_a)) / abs(float(value_a)) * 100.0) if value_a else None
        score_delta = None
        if key in scores_a and key in scores_b:
            sa = scores_a[key].get("score")
            sb = scores_b[key].get("score")
            if isinstance(sa, int | float) and isinstance(sb, int | float):
                score_delta = round(float(sb) - float(sa), 2)
        changes.append(
            {
                "key": key,
                "name": mb.get("name") or ma.get("name") or key,
                "category": mb.get("category") or ma.get("category"),
                "unit": mb.get("unit") or ma.get("unit"),
                "a": value_a,
                "b": value_b,
                "pct_change": round(pct, 2) if pct is not None else None,
                "score_delta": score_delta,
            }
        )
    changes.sort(key=lambda item: abs(item.get("pct_change") or 0), reverse=True)

    env_changes: list[str] = []
    condition_changes: list[str] = []
    for label, path in (
        ("kernel", ("hardware", "os", "kernel")),
        ("CPU governor", ("hardware", "cpu", "governor")),
        ("turbo", ("hardware", "cpu", "turbo_enabled")),
        ("hypervisor", ("hardware", "virtualization", "hypervisor")),
        ("container", ("hardware", "virtualization", "container")),
        ("baseline version", ("score", "baseline_matches", "cpu", "baseline_version")),
        ("methodology", ("methodology_version",)),
        ("profile", ("profile",)),
    ):
        a = _get(left, *path)
        b = _get(right, *path)
        if a != b:
            env_changes.append(f"{label}: {a!r} → {b!r}")
            if label in {
                "kernel",
                "CPU governor",
                "turbo",
                "baseline version",
                "methodology",
                "profile",
            }:
                condition_changes.append(f"{label} changed")
    if condition_changes and compatibility_warning is None:
        compatibility_warning = (
            "measurement conditions differ (" + ", ".join(condition_changes) + "); "
            "delta is descriptive, not a controlled A/B result"
        )

    ci_a = (score_a.get("composite_ci_low"), score_a.get("composite_ci_high"))
    ci_b = (score_b.get("composite_ci_low"), score_b.get("composite_ci_high"))
    significant = None
    if all(isinstance(v, int | float) for v in (*ci_a, *ci_b)) and composite_delta is not None:
        low_a, high_a = float(ci_a[0]), float(ci_a[1])  # type: ignore[arg-type]
        low_b, high_b = float(ci_b[0]), float(ci_b[1])  # type: ignore[arg-type]
        significant = bool(high_a < low_b or high_b < low_a)
    if not same_hardware:
        verdict = "not comparable (hardware changed)"
    elif composite_delta is None:
        verdict = "no composite score in one or both runs"
    elif significant:
        verdict = "improved" if composite_delta > 0 else "regressed"
    elif abs(composite_delta) < 2.0:
        verdict = "unchanged / within noise"
    else:
        verdict = (
            "improved (not statistically separated)"
            if composite_delta > 0
            else "regressed (not statistically separated)"
        )

    return {
        "a_run_id": left.get("run_id"),
        "b_run_id": right.get("run_id"),
        "composite_a": composite_a,
        "composite_b": composite_b,
        "composite_delta": round(composite_delta, 2) if composite_delta is not None else None,
        "ci_a": list(ci_a),
        "ci_b": list(ci_b),
        "statistically_separated": significant,
        "verdict": verdict,
        "same_hardware": same_hardware,
        "compatibility_warning": compatibility_warning,
        "subscores": subs,
        "metrics": changes,
        "environment_changes": env_changes,
        "baseline_version_a": _get(left, "score", "baseline_matches", "cpu", "baseline_version"),
        "baseline_version_b": _get(right, "score", "baseline_matches", "cpu", "baseline_version"),
    }
