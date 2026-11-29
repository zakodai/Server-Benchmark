"""Benchmark registry and entry-point plugin loading."""

from __future__ import annotations

from collections.abc import Iterable
from importlib.metadata import entry_points

from svbench.benchmarks.base import Benchmark
from svbench.benchmarks.cpu import CPUBenchmark, CPUScalingBenchmark
from svbench.benchmarks.cpu_extra import CPUApplicationBenchmark, CPUPerfBenchmark
from svbench.benchmarks.memory import MemoryBenchmark
from svbench.benchmarks.network import NetworkBenchmark
from svbench.benchmarks.storage import StorageBenchmark
from svbench.benchmarks.system import SystemBenchmark
from svbench.logging_utils import get_logger
from svbench.models import Category

_LOG = get_logger(__name__)

_BUILTIN_CLASSES: tuple[type[Benchmark], ...] = (
    CPUBenchmark,
    CPUScalingBenchmark,
    CPUApplicationBenchmark,
    CPUPerfBenchmark,
    MemoryBenchmark,
    StorageBenchmark,
    NetworkBenchmark,
    SystemBenchmark,
)


def _instantiate(plugin: object) -> Benchmark | None:
    if isinstance(plugin, Benchmark):
        return plugin
    if isinstance(plugin, type) and issubclass(plugin, Benchmark):
        return plugin()
    return None


def load_plugins() -> list[Benchmark]:
    plugins: list[Benchmark] = []
    try:
        selected = entry_points(group="svbench.benchmarks")
    except Exception as exc:
        _LOG.warning("could not enumerate benchmark plugins: %s", exc)
        return []
    for entry in selected:
        try:
            loaded = entry.load()
        except Exception as exc:
            _LOG.warning("benchmark plugin %s failed to load: %s", entry.name, exc)
            continue
        instance = _instantiate(loaded)
        if instance is None:
            _LOG.warning("benchmark plugin %s is not a Benchmark instance/class", entry.name)
            continue
        plugins.append(instance)
    return plugins


def all_benchmarks(*, include_plugins: bool = True) -> list[Benchmark]:
    instances = [cls() for cls in _BUILTIN_CLASSES]
    if include_plugins:
        instances.extend(load_plugins())
    seen: set[str] = set()
    unique: list[Benchmark] = []
    for benchmark in instances:
        if benchmark.id in seen:
            _LOG.warning("duplicate benchmark id %s ignored", benchmark.id)
            continue
        seen.add(benchmark.id)
        unique.append(benchmark)
    return unique


def select_benchmarks(
    categories: Iterable[Category], *, include_plugins: bool = True
) -> list[Benchmark]:
    wanted = set(categories)
    return [b for b in all_benchmarks(include_plugins=include_plugins) if b.category in wanted]
