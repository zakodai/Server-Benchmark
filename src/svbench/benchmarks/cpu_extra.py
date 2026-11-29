"""Additional CPU corroboration: application-like workloads and perf counters.

These metrics are informational by default.  They have no shipped baseline, so
they cannot influence the composite unless an operator adds a documented
baseline for their exact workload.  This is deliberate: IPC and cache-miss
rates depend heavily on the code being measured and are not universal
performance scores.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time

from svbench.benchmarks.base import Benchmark, MetricSpec, PlanItem, Sampler, SkippedBenchmark
from svbench.benchmarks.context import RunContext
from svbench.models import BenchmarkResult, make_metric

_JSON_CORPUS_MIB = 8
_REGEX_CORPUS_MIB = 8
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _json_corpus() -> str:
    record = {
        "host": "svbench",
        "metric": "json_parse",
        "value": 1234567,
        "tags": ["cpu", "application", "reproducible"],
        "nested": {"a": [1, 2, 3], "b": {"c": True, "d": None}},
    }
    target = _JSON_CORPUS_MIB * 1024 * 1024
    single = json.dumps(record, separators=(",", ":"))
    count = max(1, (target - 2) // (len(single) + 1))
    text = json.dumps([record] * count, separators=(",", ":"))
    # Never truncate JSON: a partial corpus is invalid input to json.loads.
    while len(text) > target and count > 1:
        count -= 1
        text = json.dumps([record] * count, separators=(",", ":"))
    while len(text) + len(single) + 1 <= target:
        count += 1
        text = json.dumps([record] * count, separators=(",", ":"))
    return text


class CPUApplicationBenchmark(Benchmark):
    id = "cpu.application"
    category = "cpu"
    name = "CPU application-like workloads"
    description = "JSON parsing and regex scanning (deep profile; informational)"

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        if ctx.config.profile != "deep":
            return False, "application-like CPU workloads run in the deep profile only"
        return True, ""

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        return [
            PlanItem(
                description="parse an 8 MiB JSON corpus repeatedly",
                builtin=True,
                notes=["informational unless a baseline is added"],
            ),
            PlanItem(
                description="scan an 8 MiB email-like text corpus with a compiled regex",
                builtin=True,
            ),
        ]

    def run(self, ctx: RunContext) -> BenchmarkResult:
        result = self.new_result()
        sampler = Sampler(ctx, result)
        json_text = _json_corpus()
        regex_text = (b"user.name+tag@example-domain.test svbench " * 300000).decode()[
            : _REGEX_CORPUS_MIB * 1024 * 1024
        ]
        result.metadata["json_sha256"] = hashlib.sha256(json_text.encode()).hexdigest()[:16]
        result.metadata["regex_sha256"] = hashlib.sha256(regex_text.encode()).hexdigest()[:16]
        duration = min(ctx.duration("cpu"), 1.5)
        runs = min(3, ctx.runs)

        def json_rate(index: int) -> float:
            target = duration if index >= 0 else 0.2
            started = time.perf_counter()
            deadline = started + target
            total = 0
            while time.perf_counter() < deadline:
                json.loads(json_text)
                total += len(json_text)
            elapsed = time.perf_counter() - started
            return total / (1024 * 1024) / elapsed

        def regex_rate(index: int) -> float:
            target = duration if index >= 0 else 0.2
            started = time.perf_counter()
            deadline = started + target
            total = 0
            while time.perf_counter() < deadline:
                _EMAIL_RE.findall(regex_text)
                total += len(regex_text)
            elapsed = time.perf_counter() - started
            return total / (1024 * 1024) / elapsed

        with ctx.pinned_to(ctx.pick_cpu()):
            sampler.measure(
                json_rate,
                MetricSpec(
                    key="cpu.app.json_parse_mib_s",
                    name="JSON parsing throughput",
                    unit="MiB/s",
                    direction="higher",
                    description="CPython json.loads on an 8 MiB JSON array corpus",
                    weight=0.0,
                    scored=False,
                    source="builtin",
                    min_value=0.01,
                    max_value=100_000.0,
                ),
                runs=runs,
            )
            sampler.measure(
                regex_rate,
                MetricSpec(
                    key="cpu.app.regex_scan_mib_s",
                    name="Regex scan throughput",
                    unit="MiB/s",
                    direction="higher",
                    description="compiled email-pattern findall over 8 MiB of text",
                    weight=0.0,
                    scored=False,
                    source="builtin",
                    min_value=0.01,
                    max_value=100_000.0,
                ),
                runs=runs,
            )
        result.status = "ok" if result.metrics else "invalid"
        return result


_PERF_EVENTS = [
    "cycles",
    "instructions",
    "cache-references",
    "cache-misses",
    "branches",
    "branch-misses",
]
_WORKER_CODE = (
    "import hashlib,time\n"
    "d=(b'svbench-reproducible-perf-corpus'*32768)\n"
    "end=time.perf_counter()+1.5\n"
    "n=0\n"
    "while time.perf_counter()<end:\n"
    " hashlib.sha256(d).digest(); n+=1\n"
    "print(n)\n"
)


def _parse_perf_csv(text: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 2:
            continue
        event = next((part for part in parts if part in _PERF_EVENTS), None)
        if event is None:
            continue
        for part in parts:
            try:
                number = float(part)
            except ValueError:
                continue
            if number >= 0:
                values[event] = number
                break
    return values


class CPUPerfBenchmark(Benchmark):
    id = "cpu.perf"
    category = "cpu"
    name = "CPU performance counters"
    description = "perf stat around a fixed SHA-256 workload (deep profile; informational)"
    external_tools = ("perf",)

    def _tool(self, ctx: RunContext) -> str | None:
        tool = ctx.environment.tool("perf")
        return tool.path if tool and tool.available else None

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        if ctx.config.profile != "deep":
            return False, "perf counters run in the deep profile only"
        if self._tool(ctx) is None:
            return False, "perf is not installed"
        return True, ""

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        perf = self._tool(ctx) or "perf"
        return [
            PlanItem(
                description="run perf stat over a fixed SHA-256 subprocess and derive IPC/cache/branch rates",
                argv=[
                    perf,
                    "stat",
                    "-x,",
                    "-e",
                    ",".join(_PERF_EVENTS),
                    "--",
                    sys.executable,
                    "-c",
                    _WORKER_CODE,
                ],
                notes=["may be blocked by perf_event_paranoid", "informational only"],
            )
        ]

    def run(self, ctx: RunContext) -> BenchmarkResult:
        perf = self._tool(ctx)
        if perf is None:
            raise SkippedBenchmark("perf is not installed")
        command = [
            perf,
            "stat",
            "-x,",
            "-e",
            ",".join(_PERF_EVENTS),
            "--",
            sys.executable,
            "-c",
            _WORKER_CODE,
        ]
        prefix = ctx.taskset_prefix(ctx.pick_cpu())
        outcome = ctx.runner.run(prefix + command, timeout=30)
        if not outcome.ok:
            raise SkippedBenchmark(
                "perf stat failed (often perf_event_paranoid or missing kernel perf support): "
                + (outcome.error or outcome.stderr.strip()[-300:] or str(outcome.returncode))
            )
        values = _parse_perf_csv(outcome.stdout + "\n" + outcome.stderr)
        result = self.new_result()
        result.metadata["command"] = " ".join(prefix + command)
        result.metadata["counters"] = values
        if values.get("cycles") and values.get("instructions"):
            ipc = values["instructions"] / values["cycles"]
            result.metrics.append(
                make_metric(
                    key="cpu.perf.ipc",
                    name="Instructions per cycle (fixed workload)",
                    category="cpu",
                    unit="instr/cycle",
                    direction="higher",
                    samples=[ipc],
                    description="perf stat IPC over a fixed SHA-256 subprocess; workload-specific",
                    source="perf",
                    scored=False,
                    weight=0.0,
                    metadata={"cycles": values["cycles"], "instructions": values["instructions"]},
                )
            )
        if values.get("cache-references"):
            miss = 100.0 * values.get("cache-misses", 0.0) / values["cache-references"]
            result.metrics.append(
                make_metric(
                    key="cpu.perf.cache_miss_pct",
                    name="Cache miss rate (fixed workload)",
                    category="cpu",
                    unit="%",
                    direction="lower",
                    samples=[miss],
                    description="perf cache-misses / cache-references; workload-specific",
                    source="perf",
                    scored=False,
                    weight=0.0,
                )
            )
        if values.get("branches"):
            miss = 100.0 * values.get("branch-misses", 0.0) / values["branches"]
            result.metrics.append(
                make_metric(
                    key="cpu.perf.branch_miss_pct",
                    name="Branch miss rate (fixed workload)",
                    category="cpu",
                    unit="%",
                    direction="lower",
                    samples=[miss],
                    description="perf branch-misses / branches; workload-specific",
                    source="perf",
                    scored=False,
                    weight=0.0,
                )
            )
        if not result.metrics:
            result.warnings.append("perf returned no usable counters")
        result.status = "ok" if result.metrics else "skipped"
        return result
