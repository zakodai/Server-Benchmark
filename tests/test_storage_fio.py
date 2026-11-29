from __future__ import annotations

import json

from svbench.benchmarks.storage import (
    Workload,
    _find_json,
    _job_stats,
    _specs_for,
)


def fio_payload() -> dict:
    return {
        "jobs": [
            {
                "jobname": "test",
                "read": {
                    "bw_bytes": 5_000_000_000,
                    "iops": 14000.0,
                    "lat_ns": {
                        "percentile": {
                            "50.000000": 60_000.0,
                            "95.000000": 120_000.0,
                            "99.000000": 800_000.0,
                            "99.900000": 2_000_000.0,
                        }
                    },
                },
                "write": {
                    "bw_bytes": 1_000_000_000,
                    "iops": 3000.0,
                    "lat_ns": {"percentile": {"50.000000": 100_000.0, "99.000000": 1_000_000.0}},
                },
            }
        ]
    }


def test_fio_stats_parse() -> None:
    stats = _job_stats(fio_payload())
    assert stats["read_mb_s"] == 5000.0
    assert stats["read_iops"] == 14000.0
    assert stats["read_p50_us"] == 60.0
    assert stats["read_p99_us"] == 800.0
    assert stats["write_mb_s"] == 1000.0
    assert stats["write_p50_us"] == 100.0


def test_find_json_tolerates_fio_banner() -> None:
    payload = _find_json("fio: warning\n" + json.dumps(fio_payload()))
    assert payload["jobs"][0]["read"]["iops"] == 14000


def test_workload_specs_weights() -> None:
    seq = Workload("read.seq_1m_q1", "read", "1m", 1, "read", "seq")
    specs = {s.key: s for s in _specs_for(seq)}
    assert specs["disk.read.seq_1m_q1.mb_s"].weight == 0.12
    assert specs["disk.read.seq_1m_q1.mb_s"].scored is True

    rand = Workload("read.rand_4k_q1", "randread", "4k", 1, "read", "rand")
    specs = {s.key: s for s in _specs_for(rand)}
    assert specs["disk.read.rand_4k_q1.iops"].weight == 0.18
    assert specs["disk.read.rand_4k_q1.p50_us"].weight == 0.10
    assert specs["disk.read.rand_4k_q1.p50_us"].direction == "lower"
    assert specs["disk.read.rand_4k_q1.p95_us"].scored is False


def test_unscored_deep_queue_depth_has_no_weight() -> None:
    workload = Workload("read.rand_4k_q64", "randread", "4k", 64, "read", "deep", scored=False)
    specs = _specs_for(workload)
    assert all(not spec.scored for spec in specs)
