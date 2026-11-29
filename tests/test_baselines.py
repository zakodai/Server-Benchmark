from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from svbench.baselines import load_baseline_db, validate_baseline_file
from svbench.baselines.resolver import link_class, match_cpu, match_network, match_storage
from svbench.baselines.schema import normalize_model_name
from svbench.errors import BaselineError


def test_seed_database_loads() -> None:
    db = load_baseline_db()
    assert db.schema_version == 1
    assert len(db.of_kind("cpu")) >= 10
    assert len(db.of_kind("storage")) >= 5
    assert len(db.of_kind("network")) >= 5
    weights = db.category_weights
    assert abs(sum(weights.values()) - 1.0) < 1e-9
    assert weights["cpu"] == pytest.approx(0.35)


def test_normalize_model_name() -> None:
    assert normalize_model_name("AMD EPYC 9654 96-Core Processor") == "epyc 9654"
    assert (
        normalize_model_name("Intel(R) Xeon(R) Platinum 8480+ CPU @ 2.00GHz")
        == "xeon platinum 8480+"
    )


def test_cpu_match_exact(epyc_hardware) -> None:
    hardware = epyc_hardware
    hardware.cpu.physical_cores = 192
    hardware.cpu.cores_per_socket = 96
    hardware.memory.memory_type = "DDR5"
    hardware.memory.speed_mts = 4800
    db = load_baseline_db()
    cls, match = match_cpu(db, hardware, 0.35)
    assert cls is not None
    assert cls.id == "amd-epyc-9654-2s-ddr5-4800"
    assert match.exact is True
    assert match.confidence >= 0.8
    assert match.confidence_label == "High"


def test_cascade_lake_vcpu_slice_can_match(epyc_hardware) -> None:
    hardware = epyc_hardware
    hardware.cpu.model = "Intel(R) Xeon(R) Silver 4216 CPU @ 2.10GHz"
    hardware.cpu.vendor = "GenuineIntel"
    hardware.cpu.microarchitecture = "Intel Cascade Lake-SP"
    hardware.cpu.sockets = 8
    hardware.cpu.physical_cores = 8
    hardware.cpu.cores_per_socket = 1
    hardware.memory.speed_mts = None
    db = load_baseline_db()
    cls, match = match_cpu(db, hardware, 0.35)
    assert cls is not None
    assert cls.id == "intel-xeon-silver-4216-1s-ddr4-2400"
    assert match.confidence >= 0.35
    assert match.confidence_label in {"Medium", "Low"}


def test_cpu_match_far_below_threshold(epyc_hardware) -> None:
    hardware = epyc_hardware
    hardware.cpu.model = "Some Unlisted CPU 9999"
    hardware.cpu.microarchitecture = "unknown"
    hardware.cpu.vendor = "MysteryVendor"
    hardware.memory.speed_mts = None
    db = load_baseline_db()
    cls, match = match_cpu(db, hardware, 0.6)
    assert cls is None
    assert "below the configured threshold" in " ".join(match.notes)


def test_storage_match_and_generic(epyc_hardware) -> None:
    db = load_baseline_db()
    cls, match = match_storage(db, "nvme-gen4", 0.35)
    assert cls is not None and cls.id == "storage-nvme-gen4"
    assert match.confidence >= 0.7
    generic, generic_match = match_storage(db, "nvme-unknown", 0.35)
    assert generic is not None and generic.id == "storage-nvme-generic"
    assert generic_match.exact is False


def test_network_match() -> None:
    db = load_baseline_db()
    cls, match = match_network(db, 10000, 0.35)
    assert cls is not None and cls.id == "network-10g"
    assert match.exact is True
    assert link_class(10000) == "10g"
    assert link_class(9700) == "10g"


def test_user_override_merges_metrics(tmp_path: Path) -> None:
    override = {
        "schema_version": 1,
        "baseline_version": "local-test",
        "classes": [
            {
                "id": "amd-epyc-9654-2s-ddr5-4800",
                "kind": "cpu",
                "name": "AMD EPYC 9654",
                "models": ["EPYC 9654"],
                "microarchitecture_family": "amd-zen4",
                "sockets": 2,
                "cores_per_socket": 96,
                "cores_total": 192,
                "confidence": 0.95,
                "provenance": "local calibration",
                "metrics": {
                    "cpu.single.sha256_mb_s": {
                        "expected": 2400,
                        "p5": 2100,
                        "p95": 2700,
                        "direction": "higher",
                        "unit": "MiB/s",
                        "method": "local",
                    }
                },
            }
        ],
    }
    path = tmp_path / "override.yaml"
    path.write_text(yaml.safe_dump(override), encoding="utf-8")
    db = load_baseline_db(path)
    cls = db.by_id("amd-epyc-9654-2s-ddr5-4800")
    assert cls is not None
    assert cls.confidence == 0.95
    assert cls.metrics["cpu.single.sha256_mb_s"].expected == 2400
    assert cls.metrics["cpu.multi.sha256_mb_s"].expected == 30000


def test_invalid_baseline_rejected(tmp_path: Path) -> None:
    document = {
        "schema_version": 1,
        "classes": [
            {
                "id": "bad",
                "kind": "cpu",
                "models": ["bad"],
                "metrics": {
                    "x": {"expected": 10, "p5": 20, "p95": 5, "direction": "higher", "unit": "x"}
                },
            }
        ],
    }
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(BaselineError):
        load_baseline_db(path)


def test_validate_file_reports_errors(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"schema_version": 99, "classes": []}), encoding="utf-8")
    errors, counts = validate_baseline_file(path)
    assert errors
    assert counts == {}


def test_discovery_baseline_smoke(epyc_hardware) -> None:
    assert epyc_hardware.fingerprint()
    db = load_baseline_db()
    _cls, match = match_cpu(db, epyc_hardware, 0.35)
    assert match.class_id
