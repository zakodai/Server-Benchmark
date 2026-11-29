"""Aggregate hardware and environment discovery.

Each collector is isolated: a failure in one subsystem is recorded as a warning
instead of aborting the run.  This matters on locked-down cloud guests where
SMART, dmidecode or thermal sensors are unavailable.
"""

from __future__ import annotations

import platform

from svbench.discovery.cpu import discover_cpu
from svbench.discovery.memory import discover_memory
from svbench.discovery.network import discover_network
from svbench.discovery.osinfo import discover_os
from svbench.discovery.platform import discover_platform
from svbench.discovery.storage import discover_storage
from svbench.discovery.thermal import discover_thermal
from svbench.discovery.virtualization import discover_virtualization
from svbench.logging_utils import get_logger
from svbench.models import EnvironmentInfo, HardwareInfo
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)


def discover_hardware(
    fs: HostFS | None = None,
    runner: CommandRunner | None = None,
    *,
    root: str = "/",
    include_smart: bool = True,
) -> HardwareInfo:
    fs = fs or HostFS(root)
    runner = runner or CommandRunner()
    hardware = HardwareInfo()
    hardware.platform_supported = bool(fs.exists("/proc/cpuinfo")) or bool(
        fs.exists("/sys/class/dmi/id")
    )

    def guarded(name: str, fn):  # type: ignore[no-untyped-def]
        try:
            return fn()
        except Exception as exc:
            _LOG.exception("collector %s failed", name)
            hardware.warnings.append(f"{name} discovery failed: {exc}")
            return None

    platform_info = guarded("platform", lambda: discover_platform(fs, runner))
    if platform_info is not None:
        hardware.platform = platform_info

    cpu = guarded("cpu", lambda: discover_cpu(fs, runner))
    if cpu is not None:
        hardware.cpu = cpu
        hardware.warnings.extend(cpu.warnings)

    memory = guarded("memory", lambda: discover_memory(fs, runner, cpu.numa_nodes if cpu else None))
    if memory is not None:
        hardware.memory = memory
        hardware.warnings.extend(memory.warnings)

    storage = guarded("storage", lambda: discover_storage(fs, runner, include_smart=include_smart))
    if storage is not None:
        hardware.storage = storage
        failing = [d.name for d in storage if d.smart.status.value == "failing"]
        if failing:
            hardware.warnings.append(f"SMART reports failing health on: {', '.join(failing)}")

    network = guarded("network", lambda: discover_network(fs, runner))
    if network is not None:
        hardware.network = network

    virtualization = guarded(
        "virtualization",
        lambda: discover_virtualization(fs, runner, hardware.platform),
    )
    if virtualization is not None:
        hardware.virtualization = virtualization

    thermal = guarded("thermal", lambda: discover_thermal(fs, runner))
    if thermal is not None:
        hardware.thermal = thermal

    os_info = guarded("os", lambda: discover_os(fs, runner))
    if os_info is not None:
        hardware.os = os_info
        hardware.warnings.extend(os_info.warnings)

    if not hardware.platform_supported:
        hardware.warnings.append(
            "Linux /proc and /sys were not found; run svbench on the target Linux host "
            "(or pass --root pointing at a captured sysroot)"
        )
    # Deduplicate while preserving order.
    hardware.warnings = list(dict.fromkeys(hardware.warnings))
    return hardware


def discover_environment(
    hardware: HardwareInfo,
    fs: HostFS | None = None,
    runner: CommandRunner | None = None,
) -> EnvironmentInfo:
    from svbench.discovery.tools import probe_environment

    fs = fs or HostFS("/")
    runner = runner or CommandRunner()
    return probe_environment(fs, runner, hardware)


def system_identity() -> str:
    """A short human-readable identity line for logs and reports."""
    return f"{platform.node()} | {platform.platform()}"
