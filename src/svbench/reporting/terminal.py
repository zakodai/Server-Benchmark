"""Human-readable terminal report (ANSI, no hard dependency on rich)."""

from __future__ import annotations

import os
import shutil
import sys
from typing import Any

CATEGORY_ORDER = ["cpu", "memory", "storage", "network", "system"]
CATEGORY_LABELS = {
    "cpu": "CPU",
    "memory": "Memory",
    "storage": "Storage",
    "network": "Network",
    "system": "System / efficiency",
}


def _use_color(color: bool | None) -> bool:
    if color is not None:
        return color
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


class _Paint:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def __call__(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self("1", text)

    def dim(self, text: str) -> str:
        return self("2", text)

    def green(self, text: str) -> str:
        return self("32", text)

    def yellow(self, text: str) -> str:
        return self("33", text)

    def red(self, text: str) -> str:
        return self("31", text)

    def cyan(self, text: str) -> str:
        return self("36", text)


def _get(data: Any, *path: str, default: Any = None) -> Any:
    current = data
    for key in path:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
        if current is None:
            return default
    return current


def _score_color(paint: _Paint, score: float | None) -> str:
    if score is None:
        return paint.dim("n/a")
    text = f"{score:.1f}"
    if score >= 85:
        return paint.green(text)
    if score >= 65:
        return paint.yellow(text)
    return paint.red(text)


def _bar(value: float | None, width: int = 30, master: str = "#", empty: str = ".") -> str:
    if value is None:
        return empty * width
    fraction = max(0.0, min(1.0, value / 100.0))
    filled = int(round(width * fraction))
    return master * filled + empty * (width - filled)


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if abs(value) >= 1000:
            return f"{value:,.0f}"
        if abs(value) >= 10:
            return f"{value:.1f}"
        return f"{value:.{digits}f}"
    return str(value)


def _section(title: str, paint: _Paint) -> str:
    return (
        "\n"
        + paint.bold(paint.cyan(title))
        + "\n"
        + paint.dim("─" * min(78, shutil.get_terminal_size((100, 30)).columns))
    )


def render_terminal(
    data: dict[str, Any], *, color: bool | None = None, width: int | None = None
) -> str:
    paint = _Paint(_use_color(color))
    width = width or min(110, shutil.get_terminal_size((110, 30)).columns)
    run_id = _get(data, "run_id", default="?")
    profile = _get(data, "profile", default="?")
    created = _get(data, "created_at", default="")
    host = _get(data, "hostname") or _get(data, "hardware", "os", "hostname") or "unknown"
    hardware = _get(data, "hardware", default={})
    score = _get(data, "score", default={}) or {}
    valid = bool(score.get("valid", bool(score)))
    composite = score.get("composite") if valid else None

    lines: list[str] = []
    lines.append(paint.bold("svbench") + paint.dim("  Linux server performance report"))
    lines.append(paint.dim(f"run {run_id}  ·  profile {profile}  ·  {host}  ·  {created}"))
    if _get(data, "tool_version"):
        lines.append(
            paint.dim(
                f"tool {_get(data, 'tool_version')}  ·  methodology {_get(data, 'methodology_version') or '?'}  ·  "
                f"schema {_get(data, 'schema_version')}"
            )
        )

    lines.append("")
    if valid and composite is not None:
        ci_low, ci_high = score.get("composite_ci_low"), score.get("composite_ci_high")
        confidence = score.get("confidence", "Low")
        lines.append(
            paint.bold("COMPOSITE SCORE  ")
            + paint.bold(_score_color(paint, composite))
            + paint.bold(" / 100")
            + f"   {paint.dim('95% CI')} {_fmt(ci_low,1)}–{_fmt(ci_high,1)}   "
            + paint.dim("confidence")
            + f" {confidence} ({_fmt(score.get('confidence_score'),2)})"
        )
        lines.append("  " + _bar(composite, 46))
        lines.append(
            paint.dim(
                f"  baseline coverage {_fmt((score.get('coverage') or 0) * 100, 1)}% · "
                f"baseline {_get(score, 'baseline_matches', 'cpu', 'baseline_version', default='?')}"
            )
        )
        if score.get("virtualization_tax") is not None:
            lines.append(
                paint.yellow(
                    f"  virtualization shortfall vs bare-metal class: {score['virtualization_tax']:.1f}% "
                    "(reported, not deducted)"
                )
            )
        if score.get("explanation"):
            lines.append("  " + _get(score, "explanation", default=""))
    else:
        lines.append(paint.bold("NO VALID PERFORMANCE SCORE"))
        explanation = score.get("explanation") or _get(
            data, "errors", default=["no score was produced"]
        )
        lines.append(f"  {explanation}")

    subscores = score.get("subscores", []) or []
    if subscores:
        lines.append(_section("SUB-SCORES", paint))
        for sub in sorted(
            subscores,
            key=lambda s: CATEGORY_ORDER.index(s.get("category", "system"))
            if s.get("category") in CATEGORY_ORDER
            else 99,
        ):
            category = sub.get("category", "?")
            label = CATEGORY_LABELS.get(category, category).ljust(19)
            weight = (sub.get("weight") or 0) * 100
            score_value = sub.get("score")
            lines.append(
                f"  {label} {_bar(score_value, 30)} "
                f"{_score_color(paint, score_value):>7}  "
                + paint.dim(f"w {weight:4.0f}%  coverage {sub.get('coverage', 0)*100:3.0f}%")
            )

    matches = score.get("baseline_matches", {}) or {}
    if matches:
        lines.append(_section("BASELINE MATCH", paint))
        for category in CATEGORY_ORDER:
            match = matches.get(category)
            if not isinstance(match, dict):
                continue
            label = CATEGORY_LABELS.get(category, category).ljust(19)
            name = match.get("class_name") or match.get("class_id") or "not matched"
            exact = "exact" if match.get("exact") else "nearest"
            confidence = match.get("confidence_label", "Low")
            conf_value = match.get("confidence", 0)
            lines.append(
                f"  {label} {name}  " + paint.dim(f"({exact}, {confidence} {conf_value:.2f})")
            )
            for diff in (match.get("differences") or [])[:2]:
                lines.append(paint.dim(f"      · {diff}"))
            for note in (match.get("notes") or [])[:1]:
                lines.append(paint.dim(f"      · {note}"))

    benchmarks = _get(data, "benchmarks", default=[]) or []
    if benchmarks:
        lines.append(_section("BENCHMARK STAGES", paint))
        for result in benchmarks:
            status = str(result.get("status"))
            status_color = (
                paint.green(status)
                if status == "ok"
                else paint.yellow(status)
                if status == "partial" or status == "skipped"
                else paint.red(status)
            )
            lines.append(
                f"  {result.get('benchmark_id')!s:<24} {status_color:<18} "
                f"{_fmt(result.get('duration_s'), 1):>7} s  {len(result.get('metrics') or [])} metrics"
            )
            reasons = (result.get("errors") or []) + (result.get("warnings") or [])
            if status in {"skipped", "failed", "invalid", "partial"} and reasons:
                lines.append(paint.dim(f"      {str(reasons[0])[:180]}"))

    metric_scores = [
        m for m in (score.get("metric_scores") or []) if m.get("source") != "efficiency-rubric"
    ]
    if metric_scores:
        lines.append(_section("MEASURED vs BASELINE", paint))
        header = (
            f"  {'metric':<34} {'measured':>12} {'expected':>12} "
            f"{'p5–p95':>18} {'score':>7} {'cv':>6}"
        )
        lines.append(paint.dim(header))
        for category in CATEGORY_ORDER:
            subset = [m for m in metric_scores if m.get("category") == category]
            if not subset:
                continue
            lines.append(paint.bold(f"  {CATEGORY_LABELS.get(category, category)}"))
            subset.sort(key=lambda m: (m.get("score", 0), -(m.get("weight") or 0)))
            for ms in subset[:8]:
                unit = ms.get("unit") or ""
                name = str(ms.get("name") or ms.get("key"))
                if len(name) > 34:
                    name = name[:31] + "..."
                measured = f"{_fmt(ms.get('measured'))} {unit}"
                expected = f"{_fmt(ms.get('expected'))} {unit}"
                band = f"{_fmt(ms.get('p5'))}–{_fmt(ms.get('p95'))}"
                score_value = ms.get("score") or 0
                lines.append(
                    f"  {name:<34} {measured:>12} {expected:>12} {band:>18} "
                    f"{_score_color(paint, score_value):>7} {_fmt((ms.get('cv') or 0)*100,1):>5}%"
                )
            if len(subset) > 8:
                lines.append(paint.dim(f"  ... {len(subset)-8} more metrics in JSON/HTML"))
    else:
        lines.append(_section("MEASUREMENTS", paint))
        for result in _get(data, "benchmarks", default=[]):
            lines.append(
                f"  {result.get('benchmark_id'):<24} {result.get('category'):<9} "
                f"{result.get('status'):<9} {len(result.get('metrics', []))} metrics"
            )

    scored_keys = {m.get("key") for m in (score.get("metric_scores") or [])}
    informational = [
        metric
        for result in benchmarks
        for metric in (result.get("metrics") or [])
        if metric.get("key") not in scored_keys and isinstance(metric.get("value"), int | float)
    ]
    if informational:
        lines.append(_section("INFORMATIONAL METRICS", paint))
        for metric in informational[:10]:
            lines.append(
                f"  {str(metric.get('name') or metric.get('key'))[:46]:<46} "
                f"{_fmt(metric.get('value')):>12} {metric.get('unit') or ''!s:<9} "
                + paint.dim(f"{metric.get('source') or ''}")
            )
        if len(informational) > 10:
            lines.append(paint.dim(f"  ... {len(informational)-10} more in JSON/HTML"))

    bottleneck_candidates = sorted(
        [
            m
            for m in (score.get("metric_scores") or [])
            if m.get("source") != "efficiency-rubric" and (m.get("weight") or 0) > 0
        ],
        key=lambda m: (m.get("score") or 0, -(m.get("weight") or 0)),
    )
    if bottleneck_candidates:
        lines.append(_section("TOP BOTTLENECKS", paint))
        for item in bottleneck_candidates[:4]:
            score_value = float(item.get("score") or 0)
            lines.append(
                f"  {_score_color(paint, score_value):>7}  {item.get('name')} "
                f"({_fmt(item.get('measured'))} {item.get('unit')} vs expected "
                f"{_fmt(item.get('expected'))} {item.get('unit')})"
            )

    deductions = score.get("deductions", []) or []
    if deductions:
        lines.append(_section("DEDUCTIONS & EXPLANATIONS", paint))
        seen: set[str] = set()
        for deduction in deductions:
            key = f"{deduction.get('code')}:{deduction.get('explanation')}"
            if key in seen:
                continue
            seen.add(key)
            points = deduction.get("points") or 0
            points_text = paint.red(f"-{points:.1f} pts") if points > 0 else paint.dim("embedded")
            lines.append(f"  {points_text:<12} {deduction.get('explanation')}")
            evidence = deduction.get("evidence")
            if evidence:
                lines.append(paint.dim(f"               evidence: {evidence}"))
    if score.get("penalties"):
        total = sum(float(p.get("points") or 0) for p in score["penalties"])
        if total:
            lines.append(paint.dim(f"  Applied global penalties: {total:.1f} points"))

    recommendations = score.get("recommendations", []) or []
    if recommendations:
        lines.append(_section("RECOMMENDATIONS", paint))
        for index, recommendation in enumerate(recommendations, 1):
            lines.append(f"  {index}. {recommendation}")

    warnings = list(
        dict.fromkeys(
            (_get(data, "warnings", default=[]) or []) + (_get(score, "warnings", default=[]) or [])
        )
    )
    if warnings:
        lines.append(_section("WARNINGS", paint))
        for warning in warnings[:10]:
            lines.append("  " + paint.yellow("! ") + str(warning))
        if len(warnings) > 10:
            lines.append(paint.dim(f"  ... {len(warnings)-10} more warnings in JSON"))

    lines.append(_section("HARDWARE", paint))
    cpu = _get(hardware, "cpu", default={})
    mem = _get(hardware, "memory", default={})
    os_info = _get(hardware, "os", default={})
    virt = _get(hardware, "virtualization", default={})
    platform = _get(hardware, "platform", default={})
    lines.append(
        f"  CPU         {cpu.get('model', 'unknown')}"
        + paint.dim(
            f"  [{cpu.get('microarchitecture', 'unknown')}]  "
            f"{cpu.get('sockets') or '?'}S × {cpu.get('cores_per_socket') or '?'} cores = "
            f"{cpu.get('physical_cores') or '?'} cores / {cpu.get('logical_threads') or '?'} threads"
        )
    )
    clocks = []
    if cpu.get("base_mhz"):
        clocks.append(f"base {float(cpu['base_mhz']):.0f} MHz")
    if cpu.get("max_mhz"):
        clocks.append(f"max {float(cpu['max_mhz']):.0f} MHz")
    if cpu.get("current_mhz"):
        clocks.append(f"now {float(cpu['current_mhz']):.0f} MHz")
    lines.append(
        "  Clocks      "
        + ", ".join(clocks or ["unknown"])
        + paint.dim(
            f"  governor={cpu.get('governor') or '?'}  turbo={_fmt(cpu.get('turbo_enabled'))}"
        )
    )
    caches = cpu.get("caches", {}) or {}
    cache_text = ", ".join(
        f"{label} {float(caches[key])/1024:.1f} MiB"
        for key, label in (("l1d_kib", "L1d"), ("l2_kib", "L2"), ("l3_kib", "L3"))
        if caches.get(key)
    )
    features = [name for name, enabled in (cpu.get("features") or {}).items() if enabled]
    lines.append("  Cache       " + (cache_text or "unknown"))
    if features:
        lines.append("  Features    " + ", ".join(features[:12]))
    mem_line = (
        f"  Memory      {_fmt(mem.get('total_gib'),1)} GiB"
        + (f"  {mem.get('memory_type') or ''}" if mem.get("memory_type") else "")
        + (f"-{mem.get('speed_mts')} MT/s" if mem.get("speed_mts") else "")
        + (f"  ECC={_fmt(mem.get('ecc'))}" if mem.get("ecc") is not None else "")
        + (f"  channels={mem.get('channels')}" if mem.get("channels") else "")
    )
    lines.append(mem_line)
    storage = _get(hardware, "storage", default=[]) or []
    if storage:
        lines.append("  Storage")
        for disk in storage[:6]:
            mounts = ", ".join(disk.get("mountpoints") or [])
            lines.append(
                f"    · {disk.get('name'):<12} {disk.get('device_class'):<13} "
                f"{_fmt((disk.get('size_bytes') or 0)/1e12,2)} TB  {disk.get('model','')[:38]}"
                + (f"  mount {mounts}" if mounts else "")
                + f"  SMART {((disk.get('smart') or {}).get('status') or 'unknown')}"
            )
    network = _get(hardware, "network", default=[]) or []
    if network:
        lines.append(
            "  Network     "
            + ", ".join(
                f"{nic.get('name')} {nic.get('speed_mbps') or '?'} Mb/s" for nic in network[:5]
            )
        )
    lines.append(
        f"  Platform    {platform.get('manufacturer') or '?'} {platform.get('product') or ''}  "
        + paint.dim(
            f"BIOS {platform.get('bios_version') or '?'}  BMC {_fmt(platform.get('bmc_present'))}"
        )
    )
    if virt.get("is_virtualized"):
        lines.append(
            "  Virtual     "
            + ", ".join(
                part
                for part in [
                    f"hypervisor={virt.get('hypervisor')}" if virt.get("hypervisor") else "",
                    f"container={virt.get('container')}" if virt.get("container") else "",
                    f"quota={virt.get('cpu_quota_cores')} cores"
                    if virt.get("cpu_quota_cores")
                    else "",
                    f"memory_limit={virt.get('memory_limit_gib')} GiB"
                    if virt.get("memory_limit_gib")
                    else "",
                ]
                if part
            )
        )
    uptime = os_info.get("uptime_s")
    boot = os_info.get("boot_time")
    uptime_text = (
        f"  uptime {_fmt(float(uptime)/3600, 1)} h" if isinstance(uptime, int | float) else ""
    )
    lines.append(
        f"  OS          {os_info.get('distro', 'unknown')}  kernel {os_info.get('kernel', '?')}  "
        f"init {os_info.get('init_system') or '?'}  tuned {os_info.get('tuned_profile') or 'none'}"
        + (f"  boot {boot}" if boot else "")
        + uptime_text
    )

    artifacts = _get(data, "artifacts", default={}) or {}
    if artifacts:
        lines.append(_section("ARTIFACTS", paint))
        for label, path in artifacts.items():
            lines.append(f"  {label:<8} {path}")
    lines.append("")
    lines.append(
        paint.dim(
            "Scores compare measured medians against documented baseline bands. "
            "Review docs/methodology.md and docs/scoring.md."
        )
    )
    return "\n".join(lines)


def render_discovery(data: dict[str, Any], *, color: bool | None = None) -> str:
    paint = _Paint(_use_color(color))
    hardware = data.get("hardware", {}) or {}
    cpu = hardware.get("cpu", {}) or {}
    mem = hardware.get("memory", {}) or {}
    platform = hardware.get("platform", {}) or {}
    virt = hardware.get("virtualization", {}) or {}
    os_info = hardware.get("os", {}) or {}
    thermal = hardware.get("thermal", {}) or {}
    environment = data.get("environment", {}) or {}
    lines = [
        paint.bold("svbench discover") + paint.dim("  hardware and environment inventory"),
        paint.dim(
            f"host {data.get('hostname') or 'unknown'} · {data.get('generated_at')} · id {data.get('hardware_id')}"
        ),
        _section("CPU", paint),
        f"  {cpu.get('model', 'unknown')}  [{cpu.get('microarchitecture', 'unknown')}]",
        paint.dim(
            f"  {cpu.get('sockets') or '?'} socket(s) · {cpu.get('physical_cores') or '?'} physical cores · "
            f"{cpu.get('logical_threads') or '?'} threads · {cpu.get('threads_per_core') or '?'} threads/core"
        ),
        paint.dim(
            f"  base {cpu.get('base_mhz') or '?'} MHz · max {cpu.get('max_mhz') or '?'} MHz · "
            f"current {cpu.get('current_mhz') or '?'} MHz · governor {cpu.get('governor') or '?'} · "
            f"turbo {_fmt(cpu.get('turbo_enabled'))}"
        ),
        paint.dim(
            "  flags: " + ", ".join(name for name, on in (cpu.get("features") or {}).items() if on)
            or "  flags: unknown"
        ),
        paint.dim(f"  caches: {cpu.get('caches')}"),
        _section("MEMORY", paint),
        f"  {_fmt(mem.get('total_gib'),1)} GiB total · {_fmt(mem.get('available_gib'),1)} GiB available · "
        + f"{mem.get('memory_type') or 'type ?'} {mem.get('speed_mts') or '?'} MT/s · ECC {_fmt(mem.get('ecc'))}"
        + paint.dim(
            f" · {mem.get('slots_populated') or '?'}/{mem.get('slots_total') or '?'} slots · "
            f"channels {mem.get('channels') or '?'} · NUMA nodes {len(mem.get('numa') or [])}"
        ),
    ]
    for module in (mem.get("modules") or [])[:8]:
        lines.append(
            paint.dim(
                f"  · {module.get('locator')}: {_fmt(module.get('size_gib'))} GiB {module.get('memory_type') or ''} {module.get('speed_mts') or ''}"
            )
        )
    lines.append(_section("STORAGE", paint))
    for disk in hardware.get("storage", []) or []:
        lines.append(
            f"  /dev/{disk.get('name')}  {disk.get('model')}  [{disk.get('device_class')}]  "
            f"{_fmt((disk.get('size_bytes') or 0)/1e12,2)} TB  {disk.get('transport')}  "
            f"SMART {((disk.get('smart') or {}).get('status'))}  mounts {', '.join(disk.get('mountpoints') or []) or '-'}"
        )
    lines.append(_section("NETWORK", paint))
    for nic in hardware.get("network", []) or []:
        lines.append(
            f"  {nic.get('name')}  {nic.get('model') or 'unknown'}  {nic.get('driver') or '?'}  "
            f"{nic.get('speed_mbps') or '?'} Mb/s  {nic.get('duplex') or ''}  MTU {nic.get('mtu') or '?'}  "
            f"PCIe {nic.get('pcie_gen') or '?'}x{nic.get('pcie_lanes') or '?'}"
        )
        if nic.get("offloads"):
            lines.append(
                paint.dim(
                    "    offloads "
                    + ", ".join(f"{k}={'on' if v else 'off'}" for k, v in nic["offloads"].items())
                )
            )
    lines.append(_section("PLATFORM", paint))
    lines.append(
        f"  {platform.get('manufacturer') or '?'} {platform.get('product') or ''}  board {platform.get('board_name') or '?'}  "
        f"BIOS {platform.get('bios_vendor') or '?'} {platform.get('bios_version') or '?'} ({platform.get('bios_date') or '?'})"
    )
    lines.append(
        f"  BMC {_fmt(platform.get('bmc_present'))} ({platform.get('bmc_type') or '?'})  cloud {platform.get('cloud_provider') or 'none'}"
    )
    lines.append(_section("VIRTUALIZATION", paint))
    lines.append(
        f"  virtualized {_fmt(virt.get('is_virtualized'))}  hypervisor {virt.get('hypervisor') or 'none'}  "
        f"container {virt.get('container') or 'none'}  cgroup v{virt.get('cgroup_version') or '?'}"
    )
    if virt.get("cpu_quota_cores") or virt.get("memory_limit_gib") or virt.get("cpuset_effective"):
        lines.append(
            paint.dim(
                f"  quota {virt.get('cpu_quota_cores') or 'none'} cores · memory limit {virt.get('memory_limit_gib') or 'none'} GiB · "
                f"cpuset {virt.get('cpuset_effective') or '?'}"
            )
        )
    lines.append(_section("THERMAL / POWER", paint))
    lines.append(
        f"  package {thermal.get('package_temp_c') or '?'} C · max core {thermal.get('max_core_temp_c') or '?'} C · "
        f"critical {thermal.get('critical_temp_c') or '?'} C · throttle events {thermal.get('thermal_throttle_events') or 0}"
    )
    for sensor in (thermal.get("sensors") or [])[:8]:
        lines.append(
            paint.dim(f"  · {sensor.get('name')}: {sensor.get('temp_c')} C [{sensor.get('kind')}]")
        )
    if thermal.get("rapl_domains"):
        lines.append(paint.dim("  RAPL domains: " + ", ".join(thermal["rapl_domains"])))
    lines.append(_section("OS / ENVIRONMENT", paint))
    lines.append(
        f"  {os_info.get('distro')}  kernel {os_info.get('kernel')}  init {os_info.get('init_system') or '?'}  tuned {os_info.get('tuned_profile') or 'none'}"
    )
    lines.append(
        paint.dim(
            f"  python {environment.get('python_version')} · openssl {environment.get('openssl_version')} · root {environment.get('is_root')}"
        )
    )
    if os_info.get("sysctls"):
        for key in (
            "vm.swappiness",
            "vm.transparent_hugepage",
            "kernel.numa_balancing",
            "net.ipv4.tcp_congestion_control",
        ):
            if key in os_info["sysctls"]:
                lines.append(paint.dim(f"  {key} = {os_info['sysctls'][key]}"))
    tools = environment.get("tools", []) or []
    if tools:
        lines.append(_section("TOOLS", paint))
        available = [t for t in tools if t.get("available")]
        missing = [t for t in tools if not t.get("available")]
        lines.append("  available: " + ", ".join(str(t.get("name")) for t in available))
        if missing:
            lines.append(
                paint.yellow("  missing:   " + ", ".join(str(t.get("name")) for t in missing))
            )
            for tool in missing[:6]:
                if tool.get("install_hint"):
                    lines.append(paint.dim(f"    {tool.get('name')}: {tool.get('install_hint')}"))
    warnings = data.get("warnings", []) or []
    if warnings:
        lines.append(_section("WARNINGS", paint))
        for warning in warnings:
            lines.append("  " + paint.yellow("! ") + str(warning))
    return "\n".join(lines)


def render_compare(
    left: dict[str, Any], right: dict[str, Any], diff: dict[str, Any], *, color: bool | None = None
) -> str:
    paint = _Paint(_use_color(color))
    lines = [
        paint.bold("svbench compare"),
        paint.dim(
            f"A: {_get(left,'run_id')}  {_get(left,'created_at')}  {_get(left,'hostname') or ''}"
        ),
        paint.dim(
            f"B: {_get(right,'run_id')}  {_get(right,'created_at')}  {_get(right,'hostname') or ''}"
        ),
        "",
    ]
    if diff.get("compatibility_warning"):
        lines.append(paint.yellow("! " + str(diff["compatibility_warning"])))
    score_a = _get(left, "score", "composite")
    score_b = _get(right, "score", "composite")
    delta = diff.get("composite_delta")
    lines.append(
        paint.bold("Composite  ")
        + f"A {_score_color(paint, score_a)}   B {_score_color(paint, score_b)}   "
        + paint.bold(f"Δ {delta:+.2f}" if isinstance(delta, int | float) else "Δ n/a")
    )
    subs = diff.get("subscores", {}) or {}
    if subs:
        lines.append("")
        lines.append(paint.dim(f"  {'category':<20} {'A':>8} {'B':>8} {'delta':>9}"))
        for category in CATEGORY_ORDER:
            item = subs.get(category)
            if not item:
                continue
            lines.append(
                f"  {CATEGORY_LABELS.get(category, category):<20} "
                f"{_fmt(item.get('a'),1):>8} {_fmt(item.get('b'),1):>8} "
                f"{item.get('delta', 0):+9.2f}"
            )
    metrics = diff.get("metrics", []) or []
    if metrics:
        lines.append("")
        lines.append(paint.bold("Metric changes (largest first)"))
        lines.append(
            paint.dim(f"  {'metric':<36} {'A':>12} {'B':>12} {'change':>10} {'score Δ':>8}")
        )
        for item in metrics[:20]:
            name = str(item.get("name") or item.get("key"))
            if len(name) > 36:
                name = name[:33] + "..."
            change = item.get("pct_change")
            sign = f"{change:+.1f}%" if isinstance(change, int | float) else "n/a"
            lines.append(
                f"  {name:<36} {_fmt(item.get('a')):>12} {_fmt(item.get('b')):>12} "
                f"{sign:>10} {_fmt(item.get('score_delta'),1):>8}"
            )
    env_changes = diff.get("environment_changes", []) or []
    if env_changes:
        lines.append("")
        lines.append(paint.bold("Environment changes"))
        for change in env_changes:
            lines.append("  · " + str(change))
    lines.append("")
    lines.append(
        paint.dim("Deltas across different hardware are descriptive, not a valid A/B experiment.")
    )
    return "\n".join(lines)
