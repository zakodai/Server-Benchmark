"""Memory size, topology and SMBIOS module discovery."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from svbench.logging_utils import get_logger
from svbench.models import MemoryInfo, MemoryModule, NUMANode
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)

_SPEED_RE = re.compile(r"(\d+)\s*(?:MT/s|MHz)?", re.I)
_SIZE_RE = re.compile(r"([0-9.]+)\s*(KiB|MiB|GiB|TiB|KB|MB|GB|TB)", re.I)


def _kib_to_gib(value: str | None) -> float | None:
    if value is None:
        return None
    match = re.search(r"(\d+)", value)
    return int(match.group()) / (1024**2) if match else None


def _parse_meminfo(text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.rsplit(":", 1)
        match = re.search(r"(\d+)", rest)
        if match:
            values[key.strip()] = int(match.group())
    return values


def _size_to_gib(value: str) -> float | None:
    match = _SIZE_RE.search(value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).lower()
    factors = {
        "kib": 1 / 1024**2,
        "mib": 1 / 1024,
        "gib": 1,
        "tib": 1024,
        "kb": 1 / 1000**2,
        "mb": 1 / 1000,
        "gb": 1,
        "tb": 1000,
    }
    return number * factors[unit]


def parse_dmidecode_memory(text: str) -> tuple[list[MemoryModule], dict[str, str]]:
    """Parse ``dmidecode -t 16 -t 17`` output.

    Returns populated module records and physical-array facts (slots, ECC).
    """
    modules: list[MemoryModule] = []
    array: dict[str, str] = {}
    blocks = re.split(r"\n\s*\n", text)
    for block in blocks:
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        kind = ""
        for line in lines:
            stripped = line.strip()
            if stripped in {
                "Physical Memory Array",
                "Memory Device",
                "Memory Array Mapped Address",
            }:
                kind = stripped
                break
        pairs: dict[str, str] = {}
        for line in lines:
            if ":" in line:
                key, value = line.split(":", 1)
                pairs[key.strip().lower()] = value.strip()
        if kind == "Physical Memory Array":
            if "error correction type" in pairs:
                array["error_correction"] = pairs["error correction type"]
            if "number of devices" in pairs:
                array["slots_total"] = pairs["number of devices"]
            if "maximum capacity" in pairs:
                array["maximum_capacity"] = pairs["maximum capacity"]
            if "number of devices" not in pairs:
                # Some BIOSes put the slot count in a "Memory Device" block's
                # parent; no further action is possible from `-t 16` alone.
                pass
        elif kind == "Memory Device":
            size_text = pairs.get("size", "")
            if "no module" in size_text.lower() or size_text.strip() in {"", "Unknown"}:
                modules.append(MemoryModule(locator=pairs.get("locator", ""), size_gib=0.0))
                continue
            size = _size_to_gib(size_text)
            speed_match = _SPEED_RE.search(pairs.get("speed", ""))
            configured_match = _SPEED_RE.search(pairs.get("configured memory speed", ""))
            size_gib = size if size is not None else None
            modules.append(
                MemoryModule(
                    locator=pairs.get("locator", ""),
                    size_gib=size_gib,
                    memory_type=None
                    if pairs.get("type", "").lower() in {"", "unknown", "other"}
                    else pairs.get("type"),
                    speed_mts=int(speed_match.group(1)) if speed_match else None,
                    configured_speed_mts=int(configured_match.group(1))
                    if configured_match
                    else None,
                    manufacturer=pairs.get("manufacturer"),
                    part_number=pairs.get("part number"),
                    rank=pairs.get("rank"),
                )
            )
    return modules, array


def _channels_from_locators(modules: list[MemoryModule]) -> int | None:
    """Infer populated channel count from common DIMM locator spellings.

    This is a heuristic; the source is annotated and mismatches are ignored
    when the result is not a plausible server channel count.
    """
    channels: set[str] = set()
    for module in modules:
        if not module.size_gib:
            continue
        locator = module.locator.upper().replace("-", "_").replace(" ", "_")
        match = re.search(r"([A-P])\d+$", locator)
        if not match:
            match = re.search(r"(?:^|_)(?:DIMM|DIM|MEM)[_-]?([A-P])(?:\d|$)", locator)
        if match:
            channels.add(match.group(1))
    count = len(channels)
    if count in {2, 4, 6, 8, 12, 16}:
        return count
    return None


def discover_memory(
    fs: HostFS, runner: CommandRunner | None = None, cpu_numa: list[NUMANode] | None = None
) -> MemoryInfo:
    memory = MemoryInfo()
    meminfo = _parse_meminfo(fs.read_text("/proc/meminfo") or "")
    if meminfo:
        memory.total_gib = round(meminfo.get("MemTotal", 0) / (1024**2), 3) or None
        memory.available_gib = round(meminfo.get("MemAvailable", 0) / (1024**2), 3) or None
        memory.swap_gib = round(meminfo.get("SwapTotal", 0) / (1024**2), 3) or None
        memory.hugepages_total = meminfo.get("HugePages_Total")
        memory.hugepages_free = meminfo.get("HugePages_Free")
        huge_size = meminfo.get("Hugepagesize")
        memory.hugepage_size_kib = huge_size if huge_size else None
    else:
        memory.warnings.append("could not read /proc/meminfo")
    memory.source = "proc/sysfs"

    numa: list[NUMANode] = []
    for node_path in fs.glob("/sys/devices/system/node/node*"):
        node_id_text = Path(node_path).name.replace("node", "")
        if not node_id_text.isdigit():
            continue
        node_id = int(node_id_text)
        node_mem = _parse_meminfo(fs.read_text(f"{node_path}/meminfo") or "")
        node_cpus = ""
        if cpu_numa:
            node_cpus = next((n.cpus for n in cpu_numa if n.node_id == node_id), "")
        if not node_cpus:
            node_cpus = fs.read_text(f"{node_path}/cpulist") or ""
        memories = [v for k, v in node_mem.items() if k.endswith("MemTotal")]
        total_kib = memories[0] if memories else None
        numa.append(
            NUMANode(
                node_id=node_id,
                cpus=node_cpus.strip(),
                memory_gib=round(total_kib / (1024**2), 2) if total_kib else None,
            )
        )
    memory.numa = sorted(numa, key=lambda n: n.node_id)

    if runner is not None:
        result = runner.run(["dmidecode", "-t", "16", "-t", "17"], timeout=20)
        if result.ok and result.stdout.strip():
            modules, array = parse_dmidecode_memory(result.stdout)
            memory.modules = modules
            populated = [m for m in modules if (m.size_gib or 0) > 0]
            memory.slots_populated = len(populated) if modules else None
            memory.slots_total = (
                int(array["slots_total"]) if array.get("slots_total", "").isdigit() else None
            )
            if memory.slots_total is None and modules:
                memory.slots_total = len(modules)
            correction = array.get("error_correction", "").lower()
            if correction:
                memory.ecc = correction not in {"none", "unknown", "other"}
            speeds = [m.speed_mts for m in populated if m.speed_mts]
            if speeds:
                memory.speed_mts = Counter(speeds).most_common(1)[0][0]
            configured = [m.configured_speed_mts for m in populated if m.configured_speed_mts]
            if configured:
                memory.configured_speed_mts = Counter(configured).most_common(1)[0][0]
            types = [m.memory_type for m in populated if m.memory_type]
            if types:
                memory.memory_type = Counter(types).most_common(1)[0][0]
            memory.channels = _channels_from_locators(populated)
            if memory.channels:
                memory.source = "proc/sysfs/dmidecode (channels inferred from locators)"
        elif not result.ok:
            reason = (
                result.error or result.stderr.strip().splitlines()[-1]
                if result.stderr.strip()
                else "unavailable"
            )
            memory.warnings.append(
                f"SMBIOS memory details unavailable ({reason}); install dmidecode and run as root for type/speed/slots"
            )

    if memory.ecc is None and fs.exists("/sys/devices/system/edac/mc"):
        memory.ecc = True
        memory.warnings.append("ECC inferred from EDAC presence because SMBIOS was unavailable")
    if memory.numa and len(memory.numa) > 1:
        memory.warnings.append(
            f"{len(memory.numa)} NUMA nodes detected; bandwidth results should be interpreted per node"
        )
    return memory
