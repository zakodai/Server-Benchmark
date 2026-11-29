"""Serializable domain models shared by discovery, benchmarks, scoring and reports.

The persisted JSON is intentionally explicit rather than clever: every measured
value keeps its raw samples, statistics and provenance so a third party can
audit any score without rerunning the benchmark.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Literal, cast

from svbench.timeutil import iso_now
from svbench.utils.stats import SampleStats, summarize

Category = Literal["cpu", "memory", "storage", "network", "system"]
Direction = Literal["higher", "lower"]
BenchmarkStatus = Literal["ok", "partial", "skipped", "failed", "invalid"]

CATEGORIES: tuple[Category, ...] = ("cpu", "memory", "storage", "network", "system")


class StrEnum(str, Enum):
    """String enum with stable JSON value."""

    def __str__(self) -> str:
        return str(self.value)


class HealthStatus(StrEnum):
    OK = "ok"
    WARNING = "warning"
    FAILING = "failing"
    UNKNOWN = "unknown"


def _json_default(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="seconds")
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, set):
        return sorted(value)
    raise TypeError(f"not JSON serializable: {type(value)!r}")


def to_jsonable(value: Any) -> Any:
    """Recursively convert dataclasses/enums/paths to JSON-safe primitives."""
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [to_jsonable(v) for v in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="seconds")
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def dumps_json(value: Any, *, indent: int = 2) -> str:
    return json.dumps(to_jsonable(value), indent=indent, sort_keys=False, allow_nan=False)


# ---------------------------------------------------------------------------
# Hardware
# ---------------------------------------------------------------------------


@dataclass
class NUMANode:
    node_id: int
    cpus: str = ""
    memory_gib: float | None = None


@dataclass
class CacheInfo:
    l1d_kib: float | None = None
    l1i_kib: float | None = None
    l2_kib: float | None = None
    l3_kib: float | None = None
    l1d_instances: int | None = None
    l2_instances: int | None = None
    l3_instances: int | None = None
    source: str = "sysfs"

    @property
    def l3_mib(self) -> float | None:
        return None if self.l3_kib is None else round(self.l3_kib / 1024.0, 2)


@dataclass
class CPUInfo:
    model: str = "Unknown CPU"
    vendor: str = "unknown"
    architecture: str = "unknown"
    microarchitecture: str = "unknown"
    microarchitecture_source: str = "unavailable"
    family: int | None = None
    model_id: int | None = None
    stepping: int | None = None
    microcode: str | None = None
    sockets: int | None = None
    physical_cores: int | None = None
    cores_per_socket: int | None = None
    logical_threads: int | None = None
    threads_per_core: int | None = None
    base_mhz: float | None = None
    max_mhz: float | None = None
    min_mhz: float | None = None
    current_mhz: float | None = None
    governor: str | None = None
    scaling_driver: str | None = None
    turbo_enabled: bool | None = None
    flags: list[str] = field(default_factory=list)
    features: dict[str, bool] = field(default_factory=dict)
    caches: CacheInfo = field(default_factory=CacheInfo)
    numa_nodes: list[NUMANode] = field(default_factory=list)
    tdp_w: float | None = None
    tdp_source: str = "unknown"
    cache_reported: str | None = None
    topology_confidence: str = "medium"
    warnings: list[str] = field(default_factory=list)

    @property
    def short_name(self) -> str:
        model = self.model.strip()
        for prefix in ("Intel(R) ", "AMD ", "ARM ", "Ampere(R) "):
            if model.startswith(prefix):
                model = model[len(prefix) :]
        return model.replace("CPU ", "").strip()


@dataclass
class MemoryModule:
    locator: str = ""
    size_gib: float | None = None
    memory_type: str | None = None
    speed_mts: int | None = None
    configured_speed_mts: int | None = None
    manufacturer: str | None = None
    part_number: str | None = None
    rank: str | None = None


@dataclass
class MemoryInfo:
    total_gib: float | None = None
    available_gib: float | None = None
    swap_gib: float | None = None
    memory_type: str | None = None
    speed_mts: int | None = None
    configured_speed_mts: int | None = None
    channels: int | None = None
    slots_total: int | None = None
    slots_populated: int | None = None
    ecc: bool | None = None
    modules: list[MemoryModule] = field(default_factory=list)
    numa: list[NUMANode] = field(default_factory=list)
    hugepages_total: int | None = None
    hugepages_free: int | None = None
    hugepage_size_kib: int | None = None
    source: str = "proc/sysfs"
    warnings: list[str] = field(default_factory=list)


@dataclass
class SmartInfo:
    status: HealthStatus = HealthStatus.UNKNOWN
    temperature_c: float | None = None
    power_on_hours: int | None = None
    reallocated_sectors: int | None = None
    media_errors: int | None = None
    percentage_used: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    source: str | None = None


@dataclass
class StorageDevice:
    name: str
    model: str = "Unknown"
    vendor: str | None = None
    serial: str | None = None
    firmware: str | None = None
    size_bytes: int | None = None
    device_type: str = "unknown"  # nvme, hdd, ssd, virtual, usb
    transport: str = "unknown"  # nvme, sata, sas, usb, virtio, scsi, unknown
    rotational: bool | None = None
    sector_logical: int | None = None
    sector_physical: int | None = None
    scheduler: str | None = None
    pcie_gen: int | None = None
    pcie_lanes: int | None = None
    link_speed: str | None = None
    mountpoints: list[str] = field(default_factory=list)
    filesystems: list[str] = field(default_factory=list)
    mount_options: list[str] = field(default_factory=list)
    is_root_device: bool = False
    virtual: bool = False
    smart: SmartInfo = field(default_factory=SmartInfo)
    device_class: str = "unknown"

    @property
    def size_gib(self) -> float | None:
        return None if self.size_bytes is None else self.size_bytes / (1024**3)

    def infer_class(self) -> str:
        """Return a coarse class key used by the storage baseline resolver."""
        dtype = self.device_type.lower()
        if dtype == "nvme" or "nvme" in self.name:
            gen = self.pcie_gen
            if gen and gen >= 5:
                return "nvme-gen5"
            if gen == 4:
                return "nvme-gen4"
            if gen == 3:
                return "nvme-gen3"
            return "nvme-generic"
        if self.rotational or dtype == "hdd":
            return "hdd-7200"
        if dtype in {"sata", "sas", "ssd"}:
            return "sata-ssd"
        if dtype == "usb":
            return "usb-storage"
        if dtype == "virtual" or self.virtual:
            return "virtual-disk"
        return "unspecified"


@dataclass
class NetworkDevice:
    name: str
    model: str | None = None
    driver: str | None = None
    mac: str | None = None
    state: str | None = None
    speed_mbps: int | None = None
    duplex: str | None = None
    mtu: int | None = None
    pci_address: str | None = None
    pcie_gen: int | None = None
    pcie_lanes: int | None = None
    virtual: bool = False
    offloads: dict[str, bool] = field(default_factory=dict)
    link_modes: list[str] = field(default_factory=list)
    is_loopback: bool = False


@dataclass
class PlatformInfo:
    manufacturer: str | None = None
    product: str | None = None
    version: str | None = None
    board_vendor: str | None = None
    board_name: str | None = None
    bios_vendor: str | None = None
    bios_version: str | None = None
    bios_date: str | None = None
    chassis_type: str | None = None
    bmc_present: bool | None = None
    bmc_type: str | None = None
    ipmi_available: bool | None = None
    serial: str | None = None
    uuid: str | None = None
    cloud_provider: str | None = None


@dataclass
class VirtualizationInfo:
    is_virtualized: bool = False
    hypervisor: str | None = None
    hypervisor_vendor: str | None = None
    container: str | None = None
    cloud: str | None = None
    cgroup_version: int | None = None
    cpu_quota_cores: float | None = None
    memory_limit_gib: float | None = None
    cpuset_effective: str | None = None
    cpu_affinity: str | None = None
    detection_sources: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class ThermalSensor:
    name: str
    kind: str = "unknown"  # package, core, acpi, nvme, board
    temp_c: float | None = None
    high_c: float | None = None
    critical_c: float | None = None
    source: str = "sysfs"


@dataclass
class ThermalInfo:
    sensors: list[ThermalSensor] = field(default_factory=list)
    rapl_domains: dict[str, str] = field(default_factory=dict)
    package_temp_c: float | None = None
    max_core_temp_c: float | None = None
    thermal_throttle_events: int | None = None
    package_throttle_events: int | None = None
    power_throttle_events: int | None = None
    current_freq_mhz: float | None = None
    critical_temp_c: float | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class OSInfo:
    distro: str = "unknown"
    version: str = ""
    kernel: str = "unknown"
    kernel_cmdline: str = ""
    init_system: str | None = None
    tuned_profile: str | None = None
    sysctls: dict[str, str] = field(default_factory=dict)
    boot_time: str | None = None
    uptime_s: float | None = None
    loadavg: tuple[float, float, float] | None = None
    mitigations: dict[str, str] = field(default_factory=dict)
    time_sync: str | None = None
    aslr: str | None = None
    hugepages: str | None = None
    hostname: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class HardwareInfo:
    cpu: CPUInfo = field(default_factory=CPUInfo)
    memory: MemoryInfo = field(default_factory=MemoryInfo)
    storage: list[StorageDevice] = field(default_factory=list)
    network: list[NetworkDevice] = field(default_factory=list)
    platform: PlatformInfo = field(default_factory=PlatformInfo)
    virtualization: VirtualizationInfo = field(default_factory=VirtualizationInfo)
    thermal: ThermalInfo = field(default_factory=ThermalInfo)
    os: OSInfo = field(default_factory=OSInfo)
    collected_at: str = field(default_factory=iso_now)
    platform_supported: bool = True
    warnings: list[str] = field(default_factory=list)

    def fingerprint(self) -> str:
        """Stable hash of the hardware identity (no volatile values)."""
        identity = {
            "cpu_model": self.cpu.model,
            "cpu_cores": self.cpu.physical_cores,
            "sockets": self.cpu.sockets,
            "memory_gib": self.memory.total_gib,
            "memory_type": self.memory.memory_type,
            "memory_speed": self.memory.speed_mts,
            "storage": [d.device_class for d in self.storage],
            "hypervisor": self.virtualization.hypervisor,
            "container": self.virtualization.container,
        }
        payload = json.dumps(identity, sort_keys=True, default=str).encode()
        return hashlib.sha256(payload).hexdigest()[:16]

    def primary_disk(self, requested: str | None = None) -> StorageDevice | None:
        if requested:
            for disk in self.storage:
                if disk.name == requested or requested in disk.mountpoints:
                    return disk
            return None
        for disk in self.storage:
            if disk.is_root_device:
                return disk
        for disk in self.storage:
            if disk.mountpoints:
                return disk
        return self.storage[0] if self.storage else None


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------


@dataclass
class ToolInfo:
    name: str
    available: bool
    path: str | None = None
    version: str | None = None
    install_hint: str | None = None
    error: str | None = None


@dataclass
class EnvironmentInfo:
    root: str = "/"
    python_version: str = ""
    python_implementation: str = ""
    platform: str = ""
    openssl_version: str = ""
    zlib_version: str = ""
    compiler: str | None = None
    tools: list[ToolInfo] = field(default_factory=list)
    selected_env: dict[str, str] = field(default_factory=dict)
    is_root: bool = False
    loadavg: tuple[float, float, float] | None = None
    effective_cores: int | None = None
    cpu_affinity: str | None = None
    timestamp: str = field(default_factory=iso_now)
    warnings: list[str] = field(default_factory=list)

    def tool(self, name: str) -> ToolInfo | None:
        matches = [tool for tool in self.tools if tool.name == name]
        if not matches:
            return None
        return next((tool for tool in matches if tool.available), matches[0])


@dataclass
class ThermalSample:
    elapsed_s: float
    package_temp_c: float | None = None
    max_core_temp_c: float | None = None
    freq_mhz: float | None = None
    thermal_throttle_events: int | None = None
    power_throttle_events: int | None = None


# ---------------------------------------------------------------------------
# Measurements and results
# ---------------------------------------------------------------------------


@dataclass
class Metric:
    key: str
    name: str
    category: Category
    unit: str
    direction: Direction
    value: float
    samples: list[float] = field(default_factory=list)
    stats: SampleStats = field(default_factory=SampleStats.empty)
    description: str = ""
    source: str = "builtin"
    scored: bool = True
    weight: float = 1.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "category": self.category,
            "unit": self.unit,
            "direction": self.direction,
            "value": self.value,
            "samples": self.samples,
            "stats": self.stats.to_dict(),
            "description": self.description,
            "source": self.source,
            "scored": self.scored,
            "weight": self.weight,
            "metadata": to_jsonable(self.metadata),
        }


def make_metric(
    *,
    key: str,
    name: str,
    category: Category,
    unit: str,
    direction: Direction,
    samples: list[float],
    description: str = "",
    source: str = "builtin",
    weight: float = 1.0,
    scored: bool = True,
    outlier_method: str = "iqr",
    metadata: dict[str, Any] | None = None,
) -> Metric:
    """Build a metric from raw samples, using the median as its value."""
    stats = summarize(samples, outlier_method=outlier_method)
    return Metric(
        key=key,
        name=name,
        category=category,
        unit=unit,
        direction=direction,
        value=stats.median,
        samples=[float(v) for v in samples],
        stats=stats,
        description=description,
        source=source,
        scored=scored,
        weight=weight,
        metadata=metadata or {},
    )


@dataclass
class BenchmarkResult:
    benchmark_id: str
    category: Category
    status: BenchmarkStatus = "ok"
    started_at: str = field(default_factory=iso_now)
    duration_s: float = 0.0
    metrics: list[Metric] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    thermal: list[ThermalSample] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in {"ok", "partial"}

    def metric(self, key: str) -> Metric | None:
        return next((m for m in self.metrics if m.key == key), None)

    def metric_map(self) -> dict[str, Metric]:
        return {m.key: m for m in self.metrics}


# ---------------------------------------------------------------------------
# Baselines and scores
# ---------------------------------------------------------------------------


@dataclass
class BaselineMatch:
    kind: str
    class_id: str | None = None
    class_name: str | None = None
    exact: bool = False
    confidence: float = 0.0
    confidence_label: str = "Low"
    matched_on: list[str] = field(default_factory=list)
    differences: list[str] = field(default_factory=list)
    baseline_version: str = "unknown"
    provenance: str | None = None
    notes: list[str] = field(default_factory=list)
    virtualization_mismatch: bool = False


@dataclass
class MetricScore:
    key: str
    name: str
    category: Category
    unit: str
    measured: float
    expected: float
    p5: float | None
    p95: float | None
    direction: Direction
    ratio: float
    score: float  # 0..100 after capping at the 1.25 headroom ceiling
    raw_score: float  # 0..125 before cap
    weight: float
    effective_weight: float
    cv: float
    confidence: float
    note: str = ""
    floor: float | None = None
    source: str = "baseline"
    variance_capped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], to_jsonable(asdict(self)))


@dataclass
class SubScore:
    category: Category
    score: float
    weight: float
    coverage: float
    metrics_used: int
    metrics_expected: int
    confidence: float
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], to_jsonable(asdict(self)))


@dataclass
class Penalty:
    code: str
    category: str
    points: float
    explanation: str
    evidence: str = ""
    confidence: str = "High"

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], to_jsonable(asdict(self)))


@dataclass
class ScoreResult:
    composite: float = 0.0
    composite_ci_low: float = 0.0
    composite_ci_high: float = 0.0
    confidence: str = "Low"
    confidence_score: float = 0.0
    subscores: list[SubScore] = field(default_factory=list)
    metric_scores: list[MetricScore] = field(default_factory=list)
    penalties: list[Penalty] = field(default_factory=list)
    deductions: list[Penalty] = field(default_factory=list)
    baseline_matches: dict[str, BaselineMatch] = field(default_factory=dict)
    weights: dict[str, float] = field(default_factory=dict)
    coverage: float = 0.0
    virtualization_tax: float | None = None
    valid: bool = True
    explanation: str = ""
    recommendations: list[str] = field(default_factory=list)
    methodology_version: str = ""
    score_engine_version: str = ""
    warnings: list[str] = field(default_factory=list)

    def subscore(self, category: str) -> SubScore | None:
        return next((s for s in self.subscores if s.category == category), None)


# ---------------------------------------------------------------------------
# Whole run
# ---------------------------------------------------------------------------


@dataclass
class RunResult:
    run_id: str
    command: str = "run"
    profile: str = "standard"
    created_at: str = field(default_factory=iso_now)
    schema_version: int = 1
    tool_version: str = "0.1.1"
    methodology_version: str = "1.1"
    hostname: str | None = None
    hardware_id: str = ""
    hardware: HardwareInfo = field(default_factory=HardwareInfo)
    environment: EnvironmentInfo = field(default_factory=EnvironmentInfo)
    benchmarks: list[BenchmarkResult] = field(default_factory=list)
    score: ScoreResult | None = None
    options: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    completed: bool = False
    artifacts: dict[str, str] = field(default_factory=dict)

    def metric_map(self) -> dict[str, Metric]:
        return {m.key: m for b in self.benchmarks for m in b.metrics}

    def benchmark(self, benchmark_id: str) -> BenchmarkResult | None:
        return next((b for b in self.benchmarks if b.benchmark_id == benchmark_id), None)

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], to_jsonable(asdict(self)))

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, allow_nan=False)
