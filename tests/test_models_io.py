from __future__ import annotations

import json
from pathlib import Path

from helpers import benchmark, make_metric
from svbench.models import to_jsonable
from svbench.models_io import benchmark_result_from_dict
from svbench.state import StateStore


def test_metric_roundtrip() -> None:
    metric = make_metric("x", 10.0, category="cpu", samples=[8.0, 9.0, 10.0, 11.0, 12.0])
    result = benchmark("cpu", [metric])
    payload = json.loads(json.dumps(to_jsonable(result)))
    restored = benchmark_result_from_dict(payload)
    assert restored.benchmark_id == result.benchmark_id
    assert restored.metrics[0].value == metric.value
    assert restored.metrics[0].stats.n_used == metric.stats.n_used
    assert restored.metrics[0].metadata == metric.metadata


def test_state_store_atomic_roundtrip(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    store.save({"schema_version": 1, "items": [1, 2, 3]})
    assert store.exists()
    assert store.load() == {"schema_version": 1, "items": [1, 2, 3]}
    store.delete()
    assert not store.exists()


def test_missing_checkpoint_returns_none(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "missing.json")
    assert store.load() is None


def test_fingerprint_is_stable(epyc_hardware) -> None:
    first = epyc_hardware.fingerprint()
    second = epyc_hardware.fingerprint()
    assert first == second
    epyc_hardware.cpu.physical_cores = 96
    assert epyc_hardware.fingerprint() != first
