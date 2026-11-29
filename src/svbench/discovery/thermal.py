"""Thermal sensors, throttling counters and RAPL energy domains."""

from __future__ import annotations

import json
from pathlib import Path

from svbench.logging_utils import get_logger
from svbench.models import ThermalInfo, ThermalSample, ThermalSensor
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)


def _millidegrees(text: str | None) -> float | None:
    if text is None:
        return None
    try:
        value = float(text.strip())
    except ValueError:
        return None
    if abs(value) > 1000:
        return value / 1000.0
    return value


def _sensor_kind(name: str, label: str = "") -> str:
    haystack = f"{name} {label}".lower()
    if "package" in haystack or "tctl" in haystack or "tdie" in haystack or "cpu" in haystack:
        return "package"
    if "core" in haystack:
        return "core"
    if "nvme" in haystack or "composite" in haystack:
        return "nvme"
    if "acpi" in haystack:
        return "acpi"
    if "board" in haystack or "motherboard" in haystack:
        return "board"
    return "unknown"


def _collect_hwmon(fs: HostFS) -> list[ThermalSensor]:
    sensors: list[ThermalSensor] = []
    for hwmon in fs.glob("/sys/class/hwmon/hwmon*"):
        name = (fs.read_text(f"{hwmon}/name") or Path(hwmon).name).strip()
        for input_path in fs.glob(f"{hwmon}/temp*_input"):
            stem = Path(input_path).name.removesuffix("_input")
            label = (fs.read_text(f"{hwmon}/{stem}_label") or "").strip()
            temp = _millidegrees(fs.read_text(input_path))
            if temp is None:
                continue
            critical = _millidegrees(fs.read_text(f"{hwmon}/{stem}_crit"))
            high = _millidegrees(fs.read_text(f"{hwmon}/{stem}_max"))
            display_name = f"{name}: {label}" if label else f"{name}: {stem}"
            sensors.append(
                ThermalSensor(
                    name=display_name,
                    kind=_sensor_kind(name, label),
                    temp_c=round(temp, 1),
                    high_c=critical or high,
                    critical_c=critical,
                    source="hwmon",
                )
            )
    return sensors


def _collect_thermal_zones(fs: HostFS) -> list[ThermalSensor]:
    sensors: list[ThermalSensor] = []
    for zone in fs.glob("/sys/class/thermal/thermal_zone*"):
        zone_type = (fs.read_text(f"{zone}/type") or Path(zone).name).strip()
        temp = _millidegrees(fs.read_text(f"{zone}/temp"))
        if temp is None:
            continue
        critical: float | None = None
        for trip in fs.glob(f"{zone}/trip_point_*_temp"):
            kind = (fs.read_text(trip.replace("_temp", "_type")) or "").strip().lower()
            if kind == "critical":
                critical = _millidegrees(fs.read_text(trip))
        sensors.append(
            ThermalSensor(
                name=f"thermal: {zone_type}",
                kind="package" if "x86_pkg" in zone_type else "acpi",
                temp_c=round(temp, 1),
                critical_c=critical,
                source="thermal-zone",
            )
        )
    return sensors


def _collect_lm_sensors(runner: CommandRunner | None) -> list[ThermalSensor]:
    if runner is None or runner.which("sensors") is None:
        return []
    result = runner.run(["sensors", "-j"], timeout=10)
    if not result.ok:
        return []
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    sensors: list[ThermalSensor] = []
    if not isinstance(data, dict):
        return sensors
    for chip, readings in data.items():
        if not isinstance(readings, dict):
            continue
        for label, values in readings.items():
            if not isinstance(values, dict):
                continue
            raw = values.get("temp1_input")
            if not isinstance(raw, int | float):
                continue
            sensors.append(
                ThermalSensor(
                    name=f"{chip}: {label}",
                    kind=_sensor_kind(chip, label),
                    temp_c=round(float(raw), 1),
                    high_c=values.get("temp1_max")
                    if isinstance(values.get("temp1_max"), int | float)
                    else None,
                    critical_c=values.get("temp1_crit")
                    if isinstance(values.get("temp1_crit"), int | float)
                    else None,
                    source="lm-sensors",
                )
            )
    return sensors


def _throttle_total(fs: HostFS, name: str) -> int | None:
    total = 0
    found = False
    for path in fs.glob(f"/sys/devices/system/cpu/cpu*/thermal_throttle/{name}"):
        value = fs.read_int(path)
        if value is not None:
            found = True
            total += value
    return total if found else None


def _current_freq_mhz(fs: HostFS) -> float | None:
    values: list[float] = []
    for path in fs.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        value = fs.read_float(path)
        if value:
            values.append(value / 1000)
    return round(sum(values) / len(values), 1) if values else None


def _rapl_domains(fs: HostFS) -> dict[str, str]:
    domains: dict[str, str] = {}
    for name_path in fs.glob("/sys/class/powercap/intel-rapl:*/name"):
        name = (fs.read_text(name_path) or "").strip()
        energy_path = name_path.removesuffix("/name") + "/energy_uj"
        if name and fs.exists(energy_path):
            domains[name] = energy_path
    return domains


def discover_thermal(fs: HostFS, runner: CommandRunner | None = None) -> ThermalInfo:
    sensors = _collect_hwmon(fs) + _collect_thermal_zones(fs)
    if not any(s.kind in {"package", "core"} for s in sensors):
        sensors.extend(_collect_lm_sensors(runner))
    info = ThermalInfo(sensors=sensors, rapl_domains=_rapl_domains(fs))
    packages = [s for s in sensors if s.kind == "package" and s.temp_c is not None]
    cores = [s for s in sensors if s.kind == "core" and s.temp_c is not None]
    if packages:
        info.package_temp_c = max(s.temp_c or 0 for s in packages)
    elif sensors:
        info.package_temp_c = max((s.temp_c or 0) for s in sensors)
    if cores:
        info.max_core_temp_c = max(s.temp_c or 0 for s in cores)
    cpu_sensors = [s for s in sensors if s.kind in {"package", "core"}]
    cpu_criticals = [s.critical_c for s in cpu_sensors if s.critical_c and s.critical_c > 0]
    all_criticals = [s.critical_c for s in sensors if s.critical_c and s.critical_c > 0]
    if cpu_criticals:
        info.critical_temp_c = min(cpu_criticals)
    elif all_criticals:
        info.critical_temp_c = min(all_criticals)
    info.thermal_throttle_events = _throttle_total(fs, "core_throttle_count")
    info.package_throttle_events = _throttle_total(fs, "package_throttle_count")
    info.current_freq_mhz = _current_freq_mhz(fs)
    if not sensors:
        info.notes.append("no readable temperature sensors; install lm-sensors for more coverage")
    if not info.rapl_domains:
        info.notes.append("RAPL energy counters unavailable; package power cannot be measured")
    return info


def thermal_snapshot(fs: HostFS, elapsed_s: float = 0.0) -> ThermalSample:
    """Cheap per-second sample used during benchmark execution."""
    hwmon = _collect_hwmon(fs)
    packages = [s.temp_c for s in hwmon if s.kind == "package" and s.temp_c is not None]
    cores = [s.temp_c for s in hwmon if s.kind == "core" and s.temp_c is not None]
    package_temp = max(packages) if packages else None
    if package_temp is None:
        zones = _collect_thermal_zones(fs)
        values = [s.temp_c for s in zones if s.temp_c is not None]
        package_temp = max(values) if values else None
    return ThermalSample(
        elapsed_s=round(elapsed_s, 3),
        package_temp_c=round(package_temp, 1) if package_temp is not None else None,
        max_core_temp_c=round(max(cores), 1) if cores else None,
        freq_mhz=_current_freq_mhz(fs),
        thermal_throttle_events=_throttle_total(fs, "core_throttle_count"),
        power_throttle_events=_throttle_total(fs, "package_throttle_count"),
    )


def rapl_energy_snapshot(fs: HostFS, domains: dict[str, str]) -> dict[str, int]:
    values: dict[str, int] = {}
    for name, path in domains.items():
        value = fs.read_int(path)
        if value is not None:
            values[name] = value
    return values


def rapl_energy_delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    deltas: dict[str, int] = {}
    for name, value in after.items():
        if name in before and value >= before[name]:
            deltas[name] = value - before[name]
    return deltas
