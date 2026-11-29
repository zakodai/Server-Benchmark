from __future__ import annotations

import json
from pathlib import Path

from helpers import FakeRunner, result
from svbench.benchmarks.context import RunContext
from svbench.benchmarks.network import NetworkBenchmark
from svbench.benchmarks.storage import StorageBenchmark
from svbench.models import ToolInfo

FIO_JSON = {
    "jobs": [
        {
            "jobname": "svbench",
            "read": {
                "bw_bytes": 5_000_000_000,
                "iops": 14000,
                "lat_ns": {
                    "percentile": {
                        "50.000000": 60000,
                        "95.000000": 120000,
                        "99.000000": 800000,
                        "99.900000": 2000000,
                    }
                },
            },
            "write": {
                "bw_bytes": 1_000_000_000,
                "iops": 3000,
                "lat_ns": {"percentile": {"50.000000": 100000, "99.000000": 1000000}},
            },
        }
    ]
}

IPERF_JSON = {
    "end": {
        "sum_sent": {"bits_per_second": 9.3e9, "retransmits": 2},
        "sum_received": {"bits_per_second": 9.2e9},
    }
}


def test_storage_benchmark_with_mocked_fio(
    run_context: RunContext, tmp_path: Path, monkeypatch
) -> None:
    # The benchmark is Linux-only; exercise its orchestration on any test host.
    monkeypatch.setattr("svbench.benchmarks.storage._storage_supported", lambda: True)
    test_file = tmp_path / "existing-read-target.bin"
    test_file.write_bytes(b"\x00" * (1024 * 1024))
    run_context.config.disk_test_file = str(test_file)
    run_context.config.runs = 2
    runner = FakeRunner(
        available={"fio"},
        responses={"fio": result(["fio"], json.dumps(FIO_JSON))},
    )
    run_context.runner = runner  # type: ignore[assignment]
    run_context.environment.tools.append(
        ToolInfo(name="fio", available=True, path="/usr/bin/fio", version="fio-3.36")
    )
    benchmark = StorageBenchmark()
    available, reason = benchmark.available(run_context)
    assert available, reason
    outcome = benchmark.run(run_context)
    assert outcome.status == "ok"
    assert outcome.metric("disk.read.seq_1m_q1.mb_s") is not None
    assert outcome.metric("disk.read.rand_4k_q1.iops") is not None
    assert outcome.metric("disk.read.rand_4k_q1.p99_us") is not None
    assert outcome.metadata["write_enabled"] is False
    assert any("--readonly" in w["command"] for w in outcome.metadata["workloads"])


def test_network_benchmark_with_mocked_iperf(run_context: RunContext, monkeypatch) -> None:
    run_context.config.iperf_server = "127.0.0.1"
    run_context.config.iperf_port = 1
    run_context.config.runs = 2
    run_context.config.iperf_streams = 4

    def refuse(*_args, **_kwargs):
        raise OSError("connection refused in test")

    monkeypatch.setattr("svbench.benchmarks.network.socket.create_connection", refuse)
    runner = FakeRunner(
        available={"iperf3"},
        responses={"iperf3": result(["iperf3"], json.dumps(IPERF_JSON))},
    )
    run_context.runner = runner  # type: ignore[assignment]
    run_context.environment.tools.append(
        ToolInfo(name="iperf3", available=True, path="/usr/bin/iperf3", version="iperf 3.16")
    )
    benchmark = NetworkBenchmark()
    available, reason = benchmark.available(run_context)
    assert available, reason
    outcome = benchmark.run(run_context)
    assert outcome.status == "ok"
    upload = outcome.metric("net.tcp.gbps")
    retransmits = outcome.metric("net.tcp.retransmits")
    assert upload is not None and upload.value == 9.3
    assert retransmits is not None and retransmits.value == 2
    assert outcome.metadata["port"] == 1
    assert outcome.metadata["streams"] == 4
