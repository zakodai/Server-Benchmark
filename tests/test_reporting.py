from __future__ import annotations

import json

from helpers import EPYC, FakeRunner
from svbench.discovery import discover_hardware
from svbench.reporting.compare import compare_runs
from svbench.reporting.html import render_html
from svbench.reporting.redact import build_redactor, redact_run_dict
from svbench.reporting.terminal import render_compare, render_discovery, render_terminal
from svbench.utils.fs import HostFS


def sample_run(epyc_hardware) -> dict:
    return {
        "schema_version": 1,
        "tool_version": "0.1.0",
        "methodology_version": "1.0",
        "run_id": "20260101T000000Z-abc123",
        "profile": "quick",
        "created_at": "2026-01-01T00:00:00+00:00",
        "hostname": "secret-host-01",
        "hardware_id": "abc",
        "hardware": {
            "cpu": {
                "model": "AMD EPYC 9654",
                "microarchitecture": "AMD Zen 4 (Genoa)",
                "sockets": 2,
                "physical_cores": 192,
                "logical_threads": 384,
                "governor": "performance",
                "turbo_enabled": True,
                "caches": {"l3_kib": 393216},
                "features": {"avx2": True, "avx512": True},
            },
            "memory": {"total_gib": 768, "memory_type": "DDR5", "speed_mts": 4800},
            "storage": [
                {
                    "name": "nvme0n1",
                    "model": "PM9A3",
                    "serial": "SECRET-SERIAL",
                    "device_class": "nvme-gen4",
                    "size_bytes": 1_920_000_000_000,
                    "mountpoints": ["/"],
                    "smart": {"status": "ok"},
                }
            ],
            "network": [{"name": "eth0", "speed_mbps": 25000, "mac": "aa:bb:cc:dd:ee:ff"}],
            "platform": {
                "manufacturer": "Dell Inc.",
                "product": "PowerEdge R7625",
                "bios_version": "2.1.3",
            },
            "virtualization": {"is_virtualized": False},
            "os": {
                "distro": "Ubuntu 24.04",
                "kernel": "6.8.0-45-generic",
                "hostname": "secret-host-01",
            },
            "thermal": {},
            "warnings": [],
        },
        "environment": {"tools": [], "effective_cores": 384, "is_root": True},
        "benchmarks": [
            {
                "benchmark_id": "cpu.builtin",
                "category": "cpu",
                "status": "ok",
                "duration_s": 12.0,
                "metrics": [
                    {
                        "key": "cpu.single.sha256_mb_s",
                        "name": "SHA-256",
                        "category": "cpu",
                        "unit": "MiB/s",
                        "direction": "higher",
                        "value": 2000,
                        "samples": [1900, 2000, 2100, 2000, 2000],
                        "stats": {"cv": 0.04, "n_used": 5},
                    }
                ],
                "warnings": [],
                "errors": [],
                "thermal": [
                    {"elapsed_s": 0, "package_temp_c": 45},
                    {"elapsed_s": 5, "package_temp_c": 70},
                    {"elapsed_s": 10, "package_temp_c": 65},
                ],
            }
        ],
        "score": {
            "composite": 82.4,
            "composite_ci_low": 78.1,
            "composite_ci_high": 86.0,
            "confidence": "Medium",
            "confidence_score": 0.67,
            "coverage": 0.72,
            "valid": True,
            "explanation": "Composite 82.4/100 from cpu 84.0.",
            "subscores": [
                {"category": "cpu", "score": 84.0, "weight": 0.35, "coverage": 1.0},
                {"category": "memory", "score": 80.0, "weight": 0.2, "coverage": 0.8},
            ],
            "metric_scores": [
                {
                    "key": "cpu.single.sha256_mb_s",
                    "name": "SHA-256",
                    "category": "cpu",
                    "unit": "MiB/s",
                    "measured": 2000,
                    "expected": 2100,
                    "p5": 1470,
                    "p95": 2730,
                    "score": 95.0,
                    "raw_score": 95.0,
                    "cv": 0.04,
                    "weight": 0.35,
                    "effective_weight": 0.35,
                    "note": "test",
                    "source": "baseline",
                }
            ],
            "deductions": [
                {
                    "code": "metric_shortfall",
                    "category": "cpu",
                    "points": 0,
                    "explanation": "SHA-256 below expected",
                }
            ],
            "recommendations": ["Run more repetitions."],
            "warnings": [],
            "baseline_matches": {
                "cpu": {
                    "class_id": "amd-epyc-9654",
                    "class_name": "AMD EPYC 9654 / 2S",
                    "exact": True,
                    "confidence": 0.86,
                    "confidence_label": "High",
                    "baseline_version": "2026.11.1",
                    "differences": [],
                    "notes": [],
                }
            },
        },
        "warnings": [],
        "errors": [],
        "artifacts": {},
    }


def test_terminal_report_renders(epyc_hardware) -> None:
    data = sample_run(epyc_hardware)
    text = render_terminal(data, color=False)
    assert "COMPOSITE SCORE" in text
    assert "82.4" in text
    assert "AMD EPYC 9654" in text
    assert "RECOMMENDATIONS" in text


def test_html_is_self_contained(epyc_hardware) -> None:
    data = sample_run(epyc_hardware)
    html = render_html(data)
    assert "<canvas" in html
    assert "Chart" in html
    assert "<script src=" not in html
    assert '<link rel="stylesheet"' not in html
    assert "SECRET-SERIAL" in html  # unredacted render keeps it


def test_redaction_removes_identifiers(epyc_hardware) -> None:
    data = sample_run(epyc_hardware)
    hardware = discover_hardware(HostFS(EPYC), FakeRunner(), include_smart=False)
    hardware.platform.serial = "SECRET-SERIAL"
    hardware.storage[0].serial = "SECRET-SERIAL"
    redactor = build_redactor(hardware, "secret-host-01")
    redacted = redact_run_dict(data, redactor)
    text = json.dumps(redacted)
    assert "SECRET-SERIAL" not in text
    assert "aa:bb:cc:dd:ee:ff" not in text
    assert "secret-host-01" not in text
    assert "[REDACTED" in text


def test_compare_reports_delta(epyc_hardware) -> None:
    left = sample_run(epyc_hardware)
    right = sample_run(epyc_hardware)
    right["run_id"] = "second"
    right["score"]["composite"] = 88.0
    right["score"]["subscores"][0]["score"] = 90.0
    diff = compare_runs(left, right)
    assert diff["composite_delta"] == 5.6
    assert diff["same_hardware"] is True
    assert diff["environment_changes"] == []
    text = render_compare(left, right, diff, color=False)
    assert "88" in text


def test_discovery_terminal_report() -> None:
    data = {
        "generated_at": "now",
        "hardware_id": "x",
        "hardware": {
            "cpu": {"model": "Test CPU", "features": {}, "caches": {}},
            "memory": {},
            "storage": [],
            "network": [],
            "platform": {},
            "virtualization": {},
            "os": {},
            "thermal": {},
        },
        "environment": {"tools": []},
        "warnings": [],
    }
    text = render_discovery(data, color=False)
    assert "Test CPU" in text
