"""External tool availability and run-environment capture."""

from __future__ import annotations

import os
import platform
import ssl
import zlib
from collections.abc import Iterable
from pathlib import Path

from svbench import METHODOLOGY_VERSION, __version__
from svbench.logging_utils import get_logger
from svbench.models import EnvironmentInfo, HardwareInfo, ToolInfo
from svbench.paths import is_linux
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)

_INSTALL_HINTS = {
    "cc": "apt-get install build-essential  (or: dnf groupinstall 'Development Tools')",
    "sysbench": "apt-get install sysbench  (or: dnf install sysbench)",
    "fio": "apt-get install fio  (or: dnf install fio)",
    "iperf3": "apt-get install iperf3  (or: dnf install iperf3)",
    "openssl": "apt-get install openssl",
    "7z": "apt-get install p7zip-full",
    "7zz": "install 7-Zip 24+ from 7-zip.org",
    "zstd": "apt-get install zstd",
    "xz": "apt-get install xz-utils",
    "perf": "apt-get install linux-perf  (kernel-version matched)",
    "smartctl": "apt-get install smartmontools",
    "dmidecode": "apt-get install dmidecode",
    "lscpu": "apt-get install util-linux",
    "lsblk": "apt-get install util-linux",
    "ethtool": "apt-get install ethtool",
    "lspci": "apt-get install pciutils",
    "ipmitool": "apt-get install ipmitool",
    "sensors": "apt-get install lm-sensors && sensors-detect",
    "numactl": "apt-get install numactl",
    "taskset": "apt-get install util-linux",
    "stress-ng": "apt-get install stress-ng",
    "netperf": "apt-get install netperf",
    "systemd-detect-virt": "apt-get install systemd",
    "chronyc": "apt-get install chrony",
    "nvme": "apt-get install nvme-cli",
    "cpuid": "apt-get install cpuid",
    "ping": "apt-get install iputils-ping",
}

_VERSION_ARGS: dict[str, list[str]] = {
    "cc": ["--version"],
    "sysbench": ["--version"],
    "fio": ["--version"],
    "iperf3": ["--version"],
    "openssl": ["version"],
    "zstd": ["--version"],
    "xz": ["--version"],
    "perf": ["--version"],
    "smartctl": ["--version"],
    "dmidecode": ["--version"],
    "lscpu": ["--version"],
    "lsblk": ["--version"],
    "ethtool": ["--version"],
    "ipmitool": ["-V"],
    "sensors": ["-v"],
    "numactl": ["--version"],
    "taskset": ["--version"],
    "stress-ng": ["--version"],
    "netperf": ["-V"],
    "lspci": ["--version"],
    "systemd-detect-virt": ["--version"],
    "chronyc": ["--version"],
    "nvme": ["version"],
    "cpuid": ["-1"],
    "ping": ["-V"],
    "7z": ["i"],
    "7zz": ["i"],
}

_TOOL_CANDIDATES: dict[str, tuple[str, ...]] = {
    "cc": ("cc", "gcc", "clang"),
    "7z": ("7z", "7zz", "7za"),
}


def _tool_paths(runner: CommandRunner, name: str) -> tuple[str | None, str | None]:
    candidates = _TOOL_CANDIDATES.get(name, (name,))
    for candidate in candidates:
        path = runner.which(candidate)
        if path:
            return candidate, path
    return None, None


def check_tools(runner: CommandRunner, names: Iterable[str] | None = None) -> list[ToolInfo]:
    wanted = list(names) if names is not None else list(_INSTALL_HINTS)
    tools: list[ToolInfo] = []
    for requested in wanted:
        actual, path = _tool_paths(runner, requested)
        if path is None:
            tools.append(
                ToolInfo(
                    name=requested,
                    available=False,
                    install_hint=_INSTALL_HINTS.get(requested),
                    error="not found on PATH",
                )
            )
            continue
        version: str | None = None
        args = _VERSION_ARGS.get(requested)
        if args:
            result = runner.run([path, *args], timeout=8)
            output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
            line = next((ln.strip() for ln in output.splitlines() if ln.strip()), None)
            version = line[:180] if line else None
        tools.append(
            ToolInfo(
                name=requested,
                available=True,
                path=path,
                version=version,
                install_hint=None,
            )
        )
    return tools


def _affinity_cpus(affinity: str | None) -> int | None:
    if not affinity:
        return None
    count = 0
    try:
        for part in affinity.split(","):
            if "-" in part:
                start, end = part.split("-", 1)
                count += int(end) - int(start) + 1
            elif part.strip():
                count += 1
    except ValueError:
        return None
    return count or None


def effective_cpu_count(hardware: HardwareInfo, affinity: str | None) -> int | None:
    candidates: list[int] = []
    affinity_count = _affinity_cpus(affinity)
    if affinity_count:
        candidates.append(affinity_count)
    quota = hardware.virtualization.cpu_quota_cores
    if quota:
        candidates.append(max(1, int(quota)))
    detected = hardware.cpu.logical_threads
    if detected:
        candidates.append(detected)
    return min(candidates) if candidates else None


def probe_environment(
    fs: HostFS,
    runner: CommandRunner,
    hardware: HardwareInfo,
    *,
    environment: dict[str, str] | None = None,
) -> EnvironmentInfo:
    affinity = hardware.virtualization.cpu_affinity
    env = EnvironmentInfo(
        root=str(fs.root),
        python_version=platform.python_version(),
        python_implementation=platform.python_implementation(),
        platform=platform.platform(),
        openssl_version=ssl.OPENSSL_VERSION,
        zlib_version=zlib.ZLIB_VERSION,
        selected_env={
            key: os.environ.get(key, "")
            for key in ("PATH", "LANG", "LC_ALL", "TZ", "PYTHONHASHSEED", "SVBENCH_PROFILE")
            if key in os.environ
        },
        is_root=(os.geteuid() == 0) if hasattr(os, "geteuid") else False,
        loadavg=hardware.os.loadavg,
        effective_cores=effective_cpu_count(hardware, affinity),
        cpu_affinity=affinity,
        warnings=[],
    )
    tools = check_tools(runner)
    env.tools = tools
    cc = next((t for t in tools if t.name == "cc"), None)
    env.compiler = cc.path if cc and cc.available else None
    if not is_linux() and fs.root == Path("/"):
        env.warnings.append(
            "svbench targets Linux; this host is not Linux and hardware discovery will be incomplete"
        )
    if not env.is_root:
        env.warnings.append(
            "not running as root: governor changes, cache dropping, SMART data and raw block-device reads may be unavailable"
        )
    missing = {t.name for t in tools if not t.available}
    if "fio" in missing:
        env.warnings.append(
            "fio not found: storage benchmarks will be skipped (install: apt-get install fio)"
        )
    if "iperf3" in missing:
        env.warnings.append("iperf3 not found: network throughput tests cannot run")
    if "cc" in missing:
        env.warnings.append(
            "no C compiler found: native memory latency/bandwidth tests will be skipped"
        )
    if "sysbench" in missing:
        env.warnings.append("sysbench not found: optional sysbench CPU corroboration is disabled")
    env.selected_env["SVBENCH_VERSION"] = __version__
    env.selected_env["SVBENCH_METHODOLOGY"] = METHODOLOGY_VERSION
    if hardware.os.kernel_cmdline:
        env.selected_env["KERNEL_CMDLINE"] = hardware.os.kernel_cmdline
    return env
