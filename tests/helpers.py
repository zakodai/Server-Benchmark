"""Test helpers shared by unit and integration tests."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from svbench.models import BenchmarkResult, Metric
from svbench.models import make_metric as models_make_metric
from svbench.utils.proc import CommandResult

FIXTURES = Path(__file__).parent / "fixtures" / "hosts"
EPYC = FIXTURES / "epyc9654"


class FakeRunner:
    """Minimal CommandRunner substitute with command-specific responses."""

    def __init__(
        self,
        *,
        available: Iterable[str] = (),
        responses: Mapping[str, Callable[[list[str]], CommandResult] | CommandResult] | None = None,
    ) -> None:
        self.available = set(available)
        self.responses = dict(responses or {})
        self.history: list[dict[str, Any]] = []
        self.dry_run = False

    def which(self, program: str) -> str | None:
        name = Path(program).name
        return f"/usr/bin/{name}" if name in self.available else None

    def run(
        self,
        argv: Iterable[str],
        *,
        timeout: float | None = None,
        check: bool = False,
        cwd: str | Path | None = None,
        input_text: str | None = None,
        env_overrides: Mapping[str, str] | None = None,
    ) -> CommandResult:
        args = [str(a) for a in argv]
        name = Path(args[0]).name
        self.history.append({"argv": args, "timeout": timeout})
        response = self.responses.get(name)
        if callable(response):
            return response(args)
        if isinstance(response, CommandResult):
            return response
        return CommandResult(argv=args, returncode=127, error=f"not mocked: {name}")


def result(argv: list[str], stdout: str = "", returncode: int = 0) -> CommandResult:
    return CommandResult(argv=argv, returncode=returncode, stdout=stdout)


def make_metric(
    key: str,
    value: float,
    *,
    category: str,
    unit: str = "MiB/s",
    direction: str = "higher",
    samples: list[float] | None = None,
    weight: float = 1.0,
    metadata: dict[str, Any] | None = None,
) -> Metric:
    return models_make_metric(
        key=key,
        name=key,
        category=category,  # type: ignore[arg-type]
        unit=unit,
        direction=direction,  # type: ignore[arg-type]
        samples=samples if samples is not None else [value] * 5,
        weight=weight,
        metadata=metadata or {},
    )


def benchmark(category: str, metrics: list[Metric], benchmark_id: str = "test") -> BenchmarkResult:
    return BenchmarkResult(
        benchmark_id=benchmark_id,
        category=category,  # type: ignore[arg-type]
        status="ok",
        metrics=metrics,
    )
