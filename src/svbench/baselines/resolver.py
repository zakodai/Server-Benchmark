"""Nearest-class baseline matching with explicit confidence."""

from __future__ import annotations

import math
import re

from svbench.baselines.loader import BaselineDB
from svbench.baselines.schema import BaselineClass, normalize_model_name
from svbench.discovery.tables import baseline_microarchitecture_family
from svbench.logging_utils import get_logger
from svbench.models import BaselineMatch, HardwareInfo

_LOG = get_logger(__name__)

_NETWORK_SPEEDS = {
    "100m": 100,
    "1g": 1000,
    "2.5g": 2500,
    "10g": 10000,
    "25g": 25000,
    "40g": 40000,
    "100g": 100000,
}


def _label(confidence: float) -> str:
    if confidence >= 0.80:
        return "High"
    if confidence >= 0.55:
        return "Medium"
    return "Low"


def _ratio_closeness(actual: float | int | None, expected: float | int | None) -> float:
    if actual is None or expected is None or actual <= 0 or expected <= 0:
        return 0.5
    return min(float(actual), float(expected)) / max(float(actual), float(expected))


def _model_matches(hardware_model: str, models: list[str]) -> tuple[bool, bool]:
    """Return (exact, contained) for normalized model names."""
    haystack = normalize_model_name(hardware_model)
    best_exact = False
    best_contained = False
    for model in models:
        needle = normalize_model_name(model)
        if not needle:
            continue
        if needle == haystack:
            best_exact = True
        elif needle in haystack or haystack in needle:
            best_contained = True
    return best_exact, best_contained


def _cpu_score(
    hardware: HardwareInfo, cls: BaselineClass
) -> tuple[float, list[str], list[str], bool]:
    cpu = hardware.cpu
    exact_model, contained = _model_matches(cpu.model, cls.models)
    if exact_model:
        model_score = 1.0
    elif contained:
        model_score = 0.88
    else:
        model_score = 0.0
    hw_family = baseline_microarchitecture_family(cpu.microarchitecture)
    cls_family = cls.microarchitecture_family or baseline_microarchitecture_family(
        cls.microarchitecture or ""
    )
    if (cls_family != "unknown" and hw_family == cls_family) or (
        cls.microarchitecture and cls.microarchitecture.lower() == cpu.microarchitecture.lower()
    ):
        micro_score = 1.0
    else:
        micro_score = 0.0
    vendor_score = (
        1.0
        if cls.vendor and cls.vendor.lower() in cpu.vendor.lower()
        else (0.5 if not cls.vendor else 0.0)
    )
    sockets_actual = cpu.sockets or 1
    sockets_expected = cls.sockets or sockets_actual
    socket_score = _ratio_closeness(sockets_actual, sockets_expected)
    cores_expected = cls.cores_total or (
        (cls.cores_per_socket or 0) * (cls.sockets or 1) if cls.cores_per_socket else None
    )
    core_score = _ratio_closeness(cpu.physical_cores, cores_expected)
    mem_speed_actual = cpu.max_mhz  # placeholder replaced below by hardware memory speed
    del mem_speed_actual
    mem_score = _ratio_closeness(hardware.memory.speed_mts, cls.memory_speed_mts)

    score = (
        0.50 * model_score
        + 0.18 * micro_score
        + 0.10 * vendor_score
        + 0.08 * socket_score
        + 0.09 * core_score
        + 0.05 * mem_score
    )
    matched: list[str] = []
    if exact_model:
        matched.append("exact CPU model")
    elif contained:
        matched.append("CPU model substring")
    if micro_score == 1.0:
        matched.append("microarchitecture")
    if vendor_score == 1.0:
        matched.append("vendor")
    differences: list[str] = []
    if cls.sockets and sockets_actual != cls.sockets:
        differences.append(f"baseline is {cls.sockets}-socket; host reports {sockets_actual}")
    if (
        cores_expected
        and cpu.physical_cores
        and abs(cpu.physical_cores - cores_expected) / cores_expected > 0.15
    ):
        differences.append(
            f"baseline has {cores_expected} physical cores; host reports {cpu.physical_cores}"
        )
    if (
        cls.memory_speed_mts
        and hardware.memory.speed_mts
        and abs(hardware.memory.speed_mts - cls.memory_speed_mts) > 200
    ):
        differences.append(
            f"baseline memory is {cls.memory_speed_mts} MT/s; host reports {hardware.memory.speed_mts} MT/s"
        )
    if micro_score == 0.0 and cls.microarchitecture:
        differences.append(
            f"microarchitecture differs (host {cpu.microarchitecture!r} vs baseline {cls.microarchitecture!r})"
        )
    core_exact = (
        not cores_expected
        or not cpu.physical_cores
        or _ratio_closeness(cpu.physical_cores, cores_expected) >= 0.85
    )
    return (
        score,
        matched,
        differences,
        exact_model and core_exact and (not cls.sockets or sockets_actual == cls.sockets),
    )


def match_cpu(
    db: BaselineDB, hardware: HardwareInfo, min_confidence: float
) -> tuple[BaselineClass | None, BaselineMatch]:
    candidates = db.of_kind("cpu")
    best_cls: BaselineClass | None = None
    best_score = -1.0
    best_parts: tuple[list[str], list[str], bool] = ([], [], False)
    for cls in candidates:
        score, matched, differences, exact = _cpu_score(hardware, cls)
        if score > best_score:
            best_score = score
            best_cls = cls
            best_parts = (matched, differences, exact)
    if best_cls is None:
        return None, BaselineMatch(
            kind="cpu", baseline_version=db.version, notes=["baseline database has no CPU classes"]
        )
    confidence = max(0.0, min(1.0, best_score * best_cls.confidence))
    matched, differences, exact = best_parts
    notes: list[str] = []
    if not exact:
        notes.append(
            "nearest hardware class; baselines are not adjusted for core-count or socket differences"
        )
    if (
        hardware.virtualization.is_virtualized
        and best_cls.match.get("environment", "bare-metal") == "bare-metal"
    ):
        notes.append(
            "host is virtualized but the baseline class is bare-metal; the observed gap is reported as a "
            "virtualization tax, not an additional penalty"
        )
    match = BaselineMatch(
        kind="cpu",
        class_id=best_cls.id,
        class_name=best_cls.label,
        exact=exact,
        confidence=round(confidence, 3),
        confidence_label=_label(confidence),
        matched_on=matched,
        differences=differences,
        baseline_version=db.version,
        provenance=best_cls.provenance,
        notes=notes,
        virtualization_mismatch=(
            hardware.virtualization.is_virtualized
            and best_cls.match.get("environment", "bare-metal") == "bare-metal"
        ),
    )
    if confidence < min_confidence:
        match.notes.append(
            f"match confidence {confidence:.2f} is below the configured threshold {min_confidence:.2f}; "
            "CPU and memory metrics are not scored"
        )
        return None, match
    return best_cls, match


def match_storage(
    db: BaselineDB, device_class: str, min_confidence: float
) -> tuple[BaselineClass | None, BaselineMatch]:
    candidates = db.of_kind("storage")
    exact = next(
        (c for c in candidates if str(c.match.get("device_class", "")) == device_class), None
    )
    chosen: BaselineClass | None = exact
    notes: list[str] = []
    if chosen is None and device_class.startswith("nvme"):
        chosen = next(
            (c for c in candidates if str(c.match.get("device_class", "")) == "nvme-generic"), None
        )
        if chosen:
            notes.append(f"no exact baseline for {device_class}; using generic NVMe class")
    if chosen is None:
        return None, BaselineMatch(
            kind="storage",
            class_id=None,
            confidence=0.0,
            confidence_label="Low",
            baseline_version=db.version,
            notes=[f"no storage baseline class for device class {device_class!r}"],
        )
    match_score = 1.0 if chosen is exact else 0.55
    confidence = round(max(0.0, min(1.0, match_score * chosen.confidence)), 3)
    match = BaselineMatch(
        kind="storage",
        class_id=chosen.id,
        class_name=chosen.label,
        exact=chosen is exact,
        confidence=confidence,
        confidence_label=_label(confidence),
        matched_on=["device class"] if chosen is exact else ["NVMe family"],
        differences=[]
        if chosen is exact
        else [f"device class {device_class} has no exact baseline"],
        baseline_version=db.version,
        provenance=chosen.provenance,
        notes=notes,
    )
    if confidence < min_confidence:
        match.notes.append(
            f"match confidence {confidence:.2f} is below the configured threshold {min_confidence:.2f}"
        )
        return None, match
    return chosen, match


def _network_speed(link_class: str | None) -> int | None:
    return _NETWORK_SPEEDS.get(link_class or "")


def match_network(
    db: BaselineDB, link_speed_mbps: int | None, min_confidence: float
) -> tuple[BaselineClass | None, BaselineMatch]:
    candidates = db.of_kind("network")
    if not candidates or not link_speed_mbps:
        return None, BaselineMatch(
            kind="network",
            confidence=0.0,
            confidence_label="Low",
            baseline_version=db.version,
            notes=["no detected NIC link speed or no network baselines"],
        )

    def speed_of(cls: BaselineClass) -> int | None:
        return _network_speed(str(cls.match.get("link_class", "")))

    exact = next((c for c in candidates if (speed_of(c) or 0) == link_speed_mbps), None)
    chosen = exact
    notes: list[str] = []
    if chosen is None:
        pool = [c for c in candidates if speed_of(c)]
        if pool:
            chosen = min(
                pool, key=lambda c: abs(math.log(max(1, speed_of(c) or 1) / link_speed_mbps))
            )
            notes.append(f"nearest link-speed class used for {link_speed_mbps} Mb/s")
    if chosen is None:
        return None, BaselineMatch(
            kind="network", baseline_version=db.version, notes=["no network baseline"]
        )
    speed = speed_of(chosen)
    closeness = _ratio_closeness(link_speed_mbps, speed)
    match_score = 1.0 if exact else max(0.0, closeness * 0.7)
    confidence = round(match_score * chosen.confidence, 3)
    match = BaselineMatch(
        kind="network",
        class_id=chosen.id,
        class_name=chosen.label,
        exact=chosen is exact,
        confidence=confidence,
        confidence_label=_label(confidence),
        matched_on=["link speed"] if exact else ["nearest link speed"],
        differences=[]
        if exact
        else [f"baseline link class {chosen.match.get('link_class')} vs {link_speed_mbps} Mb/s"],
        baseline_version=db.version,
        provenance=chosen.provenance,
        notes=notes,
    )
    if confidence < min_confidence:
        match.notes.append(
            f"match confidence {confidence:.2f} is below the configured threshold {min_confidence:.2f}"
        )
        return None, match
    return chosen, match


def primary_link_speed(hardware: HardwareInfo) -> int | None:
    speeds = [n.speed_mbps for n in hardware.network if n.speed_mbps and not n.virtual]
    return max(speeds) if speeds else None


def link_class(speed_mbps: int | None) -> str | None:
    if speed_mbps is None:
        return None
    for name, value in sorted(_NETWORK_SPEEDS.items(), key=lambda item: item[1]):
        if abs(value - speed_mbps) / value <= 0.05:
            return name
    return None


def split_network_name(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip()
