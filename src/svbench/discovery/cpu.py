"""CPU, cache, topology, frequency and feature discovery."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from svbench.discovery.tables import decode_microarchitecture, lookup_tdp
from svbench.logging_utils import get_logger
from svbench.models import CacheInfo, CPUInfo, NUMANode
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)

_FEATURE_FLAGS: dict[str, tuple[str, ...]] = {
    "avx": ("avx",),
    "avx2": ("avx2",),
    "avx512": ("avx512f",),
    "avx512_bf16": ("avx512_bf16", "avx512bf16"),
    "avx512_vnni": ("avx512_vnni", "avx512vnni"),
    "amx": ("amx_tile", "amx_bf16", "amx_int8"),
    "aes": ("aes",),
    "sha_ni": ("sha_ni",),
    "sve": ("sve",),
    "sve2": ("sve2",),
    "asimd": ("asimd",),
    "fma": ("fma",),
    "hypervisor": ("hypervisor",),
}


def parse_cpuinfo(text: str) -> list[dict[str, str]]:
    """Parse /proc/cpuinfo into one dictionary per processor block."""
    blocks: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                blocks.append(current)
                current = {}
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        current[key.strip()] = value.strip()
    if current:
        blocks.append(current)
    return blocks


def _parse_first_int(value: str | None) -> int | None:
    if not value:
        return None
    match = re.search(r"-?\d+", value)
    return int(match.group()) if match else None


def _parse_cache_size_kib(value: str) -> float | None:
    text = value.strip().lower()
    match = re.match(r"([0-9.]+)\s*([kmg]?)(?:i?b)?", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit == "g":
        number *= 1024 * 1024
    elif unit == "m":
        number *= 1024
    elif unit == "":
        # /proc/cpuinfo cache size is KiB; lscpu strings always carry a unit.
        number *= 1
    return number


def _lscpu_json(runner: CommandRunner | None) -> dict[str, Any]:
    if runner is None:
        return {}
    result = runner.run(["lscpu", "-J"], timeout=15)
    if not result.ok or not result.stdout.strip():
        return {}
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    fields = data.get("lscpu", [])
    if not isinstance(fields, list):
        return {}
    return {
        str(item.get("field", "")).rstrip(":"): str(item.get("data", "")).strip()
        for item in fields
        if isinstance(item, dict)
    }


def _sysfs_cache(fs: HostFS, cpu: CPUInfo) -> CacheInfo:
    cache = CacheInfo(source="sysfs")
    entries: dict[tuple[int, str, str], dict[str, str]] = {}
    # Only inspect cache directories that exist, deduplicating shared L3 cache
    # instances by their shared_cpu_list.
    for index in range(5):
        for cpu_path in fs.glob(f"/sys/devices/system/cpu/cpu*/cache/index{index}"):
            level = fs.read_int(f"{cpu_path}/level")
            kind = (fs.read_text(f"{cpu_path}/type") or "").strip().lower()
            if level is None:
                continue
            shared = (fs.read_text(f"{cpu_path}/shared_cpu_list") or "").strip()
            size_text = (fs.read_text(f"{cpu_path}/size") or "").strip()
            size = _parse_cache_size_kib(size_text)
            if size is None:
                continue
            # Empty shared_cpu_list must not collapse distinct per-core caches.
            group = shared or cpu_path
            key = (level, kind, group)
            entries[key] = {"size": str(size), "level": str(level), "kind": kind}
    if not entries:
        return cache
    for (level, kind, _shared), info in entries.items():
        size = float(info["size"])
        if level == 1 and kind == "data":
            cache.l1d_kib = (cache.l1d_kib or 0) + size
            cache.l1d_instances = (cache.l1d_instances or 0) + 1
        elif level == 1 and kind == "instruction":
            cache.l1i_kib = (cache.l1i_kib or 0) + size
        elif level == 2:
            cache.l2_kib = (cache.l2_kib or 0) + size
            cache.l2_instances = (cache.l2_instances or 0) + 1
        elif level == 3:
            cache.l3_kib = (cache.l3_kib or 0) + size
            cache.l3_instances = (cache.l3_instances or 0) + 1
    # Shared-cpu-list dedupe can collapse SMT siblings; normalize to the
    # number of logical CPUs plus one instance per CPU only if plausible.
    if (
        cache.l1d_instances
        and cpu.logical_threads
        and cache.l1d_instances > cpu.logical_threads * 2
    ):
        cache.l1d_instances = cpu.logical_threads
    return cache


def _lscpu_cache(lscpu: dict[str, str]) -> CacheInfo:
    cache = CacheInfo(source="lscpu")
    for field, attr in (
        ("L1d cache", "l1d_kib"),
        ("L1i cache", "l1i_kib"),
        ("L2 cache", "l2_kib"),
        ("L3 cache", "l3_kib"),
    ):
        value = lscpu.get(field)
        if not value:
            continue
        total = value.split("(")[0].strip()
        size = _parse_cache_size_kib(total)
        if size is not None:
            setattr(cache, attr, size)
        match = re.search(r"\((\d+)\s+instances?\)", value)
        if match and attr == "l1d_kib":
            cache.l1d_instances = int(match.group(1))
        elif match and attr == "l2_kib":
            cache.l2_instances = int(match.group(1))
        elif match and attr == "l3_kib":
            cache.l3_instances = int(match.group(1))
    return cache


def _parse_numa(fs: HostFS) -> list[NUMANode]:
    nodes: list[NUMANode] = []
    for node_path in fs.glob("/sys/devices/system/node/node*"):
        node_id = _parse_first_int(Path(node_path).name.replace("node", ""))
        if node_id is None:
            continue
        cpus = (fs.read_text(f"{node_path}/cpulist") or "").strip()
        nodes.append(NUMANode(node_id=node_id, cpus=cpus))
    return sorted(nodes, key=lambda n: n.node_id)


def discover_cpu(fs: HostFS, runner: CommandRunner | None = None) -> CPUInfo:
    cpu = CPUInfo()
    blocks = parse_cpuinfo(fs.read_text("/proc/cpuinfo") or "")
    lscpu = _lscpu_json(runner)

    first = blocks[0] if blocks else {}
    model = (
        lscpu.get("Model name")
        or first.get("model name")
        or first.get("Processor")
        or "Unknown CPU"
    )
    vendor = (
        lscpu.get("Vendor ID")
        or first.get("vendor_id")
        or first.get("CPU implementer")
        or "unknown"
    )
    cpu.model = " ".join(model.split())
    cpu.vendor = vendor
    cpu.architecture = lscpu.get("Architecture", cpu.architecture)
    cpu.family = _parse_first_int(lscpu.get("CPU family") or first.get("cpu family"))
    cpu.model_id = _parse_first_int(lscpu.get("Model") or first.get("model"))
    cpu.stepping = _parse_first_int(lscpu.get("Stepping") or first.get("stepping"))
    cpu.microcode = (first.get("microcode") or "").strip() or None
    cpu.flags = sorted(set((lscpu.get("Flags") or first.get("flags") or "").split()))
    flag_set = set(cpu.flags)
    for feature, aliases in _FEATURE_FLAGS.items():
        cpu.features[feature] = any(alias in flag_set for alias in aliases)
    cpu.microarchitecture, cpu.microarchitecture_source = decode_microarchitecture(
        vendor, cpu.family, cpu.model_id, cpu.model
    )
    cpu.tdp_w, cpu.tdp_source = lookup_tdp(cpu.model)
    cpu.cache_reported = first.get("cache size")

    # Topology: prefer unique (package, core) pairs over derived counts.
    package_ids: set[str] = set()
    core_pairs: set[tuple[str, str]] = set()
    for block in blocks:
        package = block.get("physical id", "0")
        core = block.get("core id")
        package_ids.add(package)
        if core is not None:
            core_pairs.add((package, core))
    logical = len(blocks) if blocks else _parse_first_int(lscpu.get("CPU(s)"))
    sockets = len(package_ids) if package_ids else _parse_first_int(lscpu.get("Socket(s)"))
    cores: int | None = len(core_pairs) if core_pairs else None
    if cores is None:
        per_socket = _parse_first_int(lscpu.get("Core(s) per socket"))
        if per_socket:
            cores = per_socket * max(1, sockets or 1)
    if cores is None and blocks:
        per_socket = _parse_first_int(first.get("cpu cores"))
        if per_socket:
            cores = per_socket * max(1, len(package_ids) or 1)
    if logical is None:
        logical = _parse_first_int(lscpu.get("CPU(s)"))
    cpu.logical_threads = logical
    cpu.physical_cores = cores
    cpu.sockets = sockets or (1 if cores else None)
    from_lscpu = _parse_first_int(lscpu.get("Core(s) per socket"))
    cpu.cores_per_socket = from_lscpu or (
        max(1, round(cores / cpu.sockets)) if cores and cpu.sockets else None
    )
    cpu.threads_per_core = _parse_first_int(lscpu.get("Thread(s) per core"))
    if cpu.threads_per_core is None and logical and cores:
        cpu.threads_per_core = max(1, round(logical / cores))

    # Frequencies and cpufreq policy.
    base = fs.read_float("/sys/devices/system/cpu/cpu0/cpufreq/base_frequency")
    base_mhz = base / 1000 if base else None
    max_khz = fs.read_float("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
    max_mhz = max_khz / 1000 if max_khz else None
    min_khz = fs.read_float("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_min_freq")
    min_mhz = min_khz / 1000 if min_khz else None
    if base_mhz is None:
        base_mhz = _parse_first_int(lscpu.get("CPU MHz")) if lscpu.get("CPU base MHz") else None
    if max_mhz is None:
        max_mhz = _parse_first_int(lscpu.get("CPU max MHz"))
    if min_mhz is None:
        min_mhz = _parse_first_int(lscpu.get("CPU min MHz"))
    cur_values: list[float] = []
    for path in fs.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        value = fs.read_float(path)
        if value:
            cur_values.append(value / 1000)
    if cur_values:
        cpu.current_mhz = round(sum(cur_values) / len(cur_values), 1)
    else:
        mhz = _parse_first_int(first.get("cpu MHz"))
        cpu.current_mhz = float(mhz) if mhz else None
    cpu.base_mhz = round(base_mhz, 1) if base_mhz else None
    cpu.max_mhz = round(max_mhz, 1) if max_mhz else None
    cpu.min_mhz = round(min_mhz, 1) if min_mhz else None
    governor_values = {
        (fs.read_text(path) or "").strip()
        for path in fs.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor")
    }
    governor_values.discard("")
    if governor_values:
        cpu.governor = ",".join(sorted(governor_values))
    cpu.scaling_driver = (
        fs.read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_driver") or ""
    ).strip() or None

    no_turbo = fs.read_int("/sys/devices/system/cpu/intel_pstate/no_turbo")
    boost = fs.read_int("/sys/devices/system/cpu/cpufreq/boost")
    if no_turbo is not None:
        cpu.turbo_enabled = no_turbo == 0
    elif boost is not None:
        cpu.turbo_enabled = boost == 1

    cpu.caches = _sysfs_cache(fs, cpu)
    if cpu.caches.l1d_kib is None and lscpu:
        cpu.caches = _lscpu_cache(lscpu)
    cpu.numa_nodes = _parse_numa(fs)

    if not blocks and not lscpu:
        cpu.warnings.append("could not read /proc/cpuinfo or lscpu; CPU profile is incomplete")
    if cpu.physical_cores and cpu.logical_threads and cpu.physical_cores > cpu.logical_threads:
        cpu.warnings.append(
            "physical core count exceeds logical thread count; topology values look inconsistent"
        )
    if cpu.governor and "performance" not in cpu.governor.split(","):
        cpu.warnings.append(f"CPU governor is {cpu.governor!r}, not 'performance'")
    if cpu.turbo_enabled is False:
        cpu.warnings.append("CPU turbo/boost is disabled at the firmware or kernel level")
    if cpu.base_mhz is None:
        cpu.warnings.append(
            "base clock is not exposed by firmware; frequency comparisons are limited"
        )
    cpu.topology_confidence = (
        "high" if core_pairs else "medium" if cpu.physical_cores and cpu.logical_threads else "low"
    )
    return cpu
