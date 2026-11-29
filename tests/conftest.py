"""Shared pytest fixtures."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers import EPYC, FakeRunner
from svbench.benchmarks.context import ProgressSink, RunContext
from svbench.config import RunConfig
from svbench.discovery import discover_environment, discover_hardware
from svbench.models import EnvironmentInfo, HardwareInfo
from svbench.utils.fs import HostFS


@pytest.fixture
def epyc_root() -> Path:
    return EPYC


@pytest.fixture
def fake_runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def epyc_hardware(epyc_root: Path, fake_runner: FakeRunner) -> HardwareInfo:
    return discover_hardware(HostFS(epyc_root), fake_runner, include_smart=False)


@pytest.fixture
def epyc_environment(
    epyc_hardware: HardwareInfo, epyc_root: Path, fake_runner: FakeRunner
) -> EnvironmentInfo:
    return discover_environment(epyc_hardware, HostFS(epyc_root), fake_runner)


@pytest.fixture
def run_config(tmp_path: Path) -> RunConfig:
    return RunConfig(
        profile="quick",
        runs=3,
        duration_s=0.2,
        pin=False,
        tune=False,
        state_dir=str(tmp_path / "state"),
        out_dir=str(tmp_path / "out"),
        output="none",
        quiet=True,
    )


@pytest.fixture
def run_context(
    run_config: RunConfig,
    epyc_hardware: HardwareInfo,
    epyc_environment: EnvironmentInfo,
    tmp_path: Path,
    fake_runner: FakeRunner,
) -> RunContext:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return RunContext(
        config=run_config,
        hardware=epyc_hardware,
        environment=epyc_environment,
        runner=fake_runner,  # type: ignore[arg-type]
        fs=HostFS(EPYC),
        workdir=work,
        progress=ProgressSink(),
        run_id="test-run",
    )


@pytest.fixture
def copy_fixture(tmp_path: Path) -> Callable[[], Path]:
    def _copy() -> Path:
        target = tmp_path / "host"
        shutil.copytree(EPYC, target)
        return target

    return _copy
