"""Operating system, kernel tuning and environmental context discovery."""

from __future__ import annotations

import contextlib
import os
import platform
from datetime import UTC, datetime
from pathlib import Path

from svbench.logging_utils import get_logger
from svbench.models import OSInfo
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)

_SYSCTLS: dict[str, str] = {
    "vm.swappiness": "vm/swappiness",
    "vm.dirty_ratio": "vm/dirty_ratio",
    "vm.dirty_background_ratio": "vm/dirty_background_ratio",
    "vm.zone_reclaim_mode": "vm/zone_reclaim_mode",
    "vm.overcommit_memory": "vm/overcommit_memory",
    "vm.transparent_hugepage": "/sys/kernel/mm/transparent_hugepage/enabled",
    "vm.transparent_hugepage_defrag": "/sys/kernel/mm/transparent_hugepage/defrag",
    "kernel.numa_balancing": "kernel/numa_balancing",
    "kernel.sched_autogroup_enabled": "kernel/sched_autogroup_enabled",
    "kernel.randomize_va_space": "kernel/randomize_va_space",
    "kernel.pid_max": "kernel/pid_max",
    "net.core.somaxconn": "net/core/somaxconn",
    "net.core.rmem_max": "net/core/rmem_max",
    "net.core.wmem_max": "net/core/wmem_max",
    "net.ipv4.tcp_congestion_control": "net/ipv4/tcp_congestion_control",
    "net.ipv4.tcp_timestamps": "net/ipv4/tcp_timestamps",
    "net.ipv4.tcp_sack": "net/ipv4/tcp_sack",
    "net.ipv4.tcp_window_scaling": "net/ipv4/tcp_window_scaling",
    "fs.file-max": "fs/file-max",
    "fs.aio-max-nr": "fs/aio-max-nr",
}


def parse_os_release(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


def _read_sysctl(fs: HostFS, key: str) -> str | None:
    target = _SYSCTLS.get(key)
    if target is None:
        return None
    if target.startswith("/"):
        text = fs.read_text(target)
    else:
        text = fs.read_text(f"/proc/sys/{target}")
    if text is None:
        return None
    return " ".join(text.split())


def _btime_iso(fs: HostFS) -> tuple[str | None, float | None]:
    uptime_text = fs.read_text("/proc/uptime")
    uptime = None
    if uptime_text:
        with contextlib.suppress(ValueError, IndexError):
            uptime = float(uptime_text.split()[0])
    btime = None
    stat_text = fs.read_text("/proc/stat") or ""
    for line in stat_text.splitlines():
        if line.startswith("btime "):
            with contextlib.suppress(ValueError, IndexError):
                btime = int(line.split()[1])
            break
    boot_iso = datetime.fromtimestamp(btime, UTC).isoformat(timespec="seconds") if btime else None
    return boot_iso, uptime


def _loadavg(fs: HostFS) -> tuple[float, float, float] | None:
    text = fs.read_text("/proc/loadavg")
    if text:
        try:
            parts = text.split()
            return (float(parts[0]), float(parts[1]), float(parts[2]))
        except (ValueError, IndexError):
            pass
    getloadavg = getattr(os, "getloadavg", None)
    if getloadavg is None:
        return None
    try:
        values = getloadavg()
        return (float(values[0]), float(values[1]), float(values[2]))
    except (OSError, AttributeError, IndexError, TypeError):
        return None


def _mitigations(fs: HostFS) -> dict[str, str]:
    values: dict[str, str] = {}
    for path in fs.glob("/sys/devices/system/cpu/vulnerabilities/*"):
        name = Path(path).name
        text = fs.read_text(path)
        if text:
            values[name] = " ".join(text.split())[:200]
    return values


def _tuned_profile(runner: CommandRunner | None) -> str | None:
    if runner is None or runner.which("tuned-adm") is None:
        return None
    result = runner.run(["tuned-adm", "active"], timeout=8)
    if not result.ok:
        return None
    for line in result.stdout.splitlines():
        if ":" in line:
            value = line.split(":", 1)[1].strip()
            if value:
                return value
    return None


def discover_os(fs: HostFS, runner: CommandRunner | None = None) -> OSInfo:
    info = OSInfo()
    os_release = parse_os_release(
        fs.read_text("/etc/os-release") or fs.read_text("/usr/lib/os-release") or ""
    )
    if os_release:
        info.distro = os_release.get("PRETTY_NAME") or os_release.get("NAME", "unknown")
        info.version = os_release.get("VERSION_ID", "")
    info.kernel = (fs.read_text("/proc/sys/kernel/osrelease") or platform.release()).strip()
    info.kernel_cmdline = " ".join((fs.read_text("/proc/cmdline") or "").split())
    info.hostname = (fs.read_text("/proc/sys/kernel/hostname") or platform.node()).strip() or None
    info.sysctls = {
        key: value
        for key, value in ((key, _read_sysctl(fs, key)) for key in _SYSCTLS)
        if value is not None
    }
    info.boot_time, info.uptime_s = _btime_iso(fs)
    info.loadavg = _loadavg(fs)
    info.mitigations = _mitigations(fs)
    info.tuned_profile = _tuned_profile(runner)
    info.aslr = info.sysctls.get("kernel.randomize_va_space")
    info.hugepages = info.sysctls.get("vm.transparent_hugepage")
    if fs.exists("/run/systemd/system"):
        info.init_system = "systemd"
    elif fs.exists("/run/openrc"):
        info.init_system = "openrc"
    elif fs.exists("/sbin/init") and not fs.exists("/run/systemd/system"):
        info.init_system = "sysv/other"
    if fs.exists("/run/systemd/timesync/synchronized"):
        info.time_sync = "systemd-timesyncd synchronized"
    elif info.init_system == "systemd":
        info.time_sync = "systemd (sync state unknown)"
    if "mitigations=off" in info.kernel_cmdline:
        info.warnings.append(
            "kernel booted with mitigations=off; results may be faster than a hardened host and are not directly comparable"
        )
    if info.tuned_profile is None:
        # Not a warning by default; tuned is optional on many distributions.
        pass
    if info.loadavg and info.loadavg[0] > 0.5 * (os.cpu_count() or 1):
        info.warnings.append(
            f"load average {info.loadavg[0]:.2f} is high; benchmark preconditions may fail"
        )
    return info
