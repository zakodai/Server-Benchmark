from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers import EPYC
from svbench.benchmarks.base import Benchmark, MetricSpec, Sampler
from svbench.config import RunConfig
from svbench.models import BenchmarkResult
from svbench.orchestrator import execute_run


class IntegrationBenchmark(Benchmark):
    id = "cpu.integration"
    category = "cpu"
    name = "Integration CPU metric"

    def run(self, ctx) -> BenchmarkResult:
        result = self.new_result()
        sampler = Sampler(ctx, result)
        sampler.measure(
            lambda index: 2000.0,
            MetricSpec(
                key="cpu.single.sha256_mb_s",
                name="Integration SHA-256",
                unit="MiB/s",
                direction="higher",
                weight=0.35,
                min_value=1.0,
            ),
            runs=2,
            warmup=1,
        )
        result.status = "ok"
        return result


@pytest.mark.integration
def test_execute_run_writes_json_and_removes_checkpoint(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "svbench.orchestrator.select_benchmarks",
        lambda categories: [IntegrationBenchmark()],
    )
    config = RunConfig(
        profile="quick",
        only={"cpu"},
        runs=2,
        duration_s=0.2,
        output="json",
        out_dir=str(tmp_path / "out"),
        state_dir=str(tmp_path / "state"),
        root=str(EPYC),
        force=True,
        tune=False,
        pin=False,
        quiet=True,
    )
    outcome = execute_run(config)
    assert outcome.json_path is not None and outcome.json_path.is_file()
    assert outcome.exit_code == 0
    assert outcome.run.score is not None and outcome.run.score.valid
    assert outcome.run.score.subscore("cpu") is not None
    data = json.loads(outcome.json_path.read_text(encoding="utf-8"))
    assert data["score"]["valid"] is True
    assert data["benchmarks"][0]["benchmark_id"] == "cpu.integration"
    assert not list((tmp_path / "state" / "checkpoints").glob("*.state.json"))


@pytest.mark.integration
def test_execute_run_respects_load_guard(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "svbench.orchestrator.select_benchmarks",
        lambda categories: [IntegrationBenchmark()],
    )
    config = RunConfig(
        profile="quick",
        only={"cpu"},
        runs=1,
        duration_s=0.2,
        output="none",
        state_dir=str(tmp_path / "state"),
        root=str(EPYC),
        tune=False,
        pin=False,
        quiet=True,
    )

    # The fixture reports a low load, so first confirm the normal path and then
    # force a high load through discovery's HardwareInfo.
    import svbench.orchestrator as orchestrator

    original = orchestrator.discover_hardware

    def high_load(*args, **kwargs):
        hardware = original(*args, **kwargs)
        hardware.os.loadavg = (999.0, 999.0, 999.0)
        return hardware

    monkeypatch.setattr(orchestrator, "discover_hardware", high_load)
    from svbench.errors import PreconditionError

    with pytest.raises(PreconditionError, match="load average"):
        execute_run(config)
