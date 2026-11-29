"""Hypervisor, container, cloud and cgroup context discovery."""

from __future__ import annotations

import os
from collections.abc import Mapping

from svbench.logging_utils import get_logger
from svbench.models import PlatformInfo, VirtualizationInfo
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)

_HYPERVISOR_MARKERS: list[tuple[str, str]] = [
    ("vmware", "VMware"),
    ("virtualbox", "VirtualBox"),
    ("innotek", "VirtualBox"),
    ("xen", "Xen"),
    ("bochs", "Bochs"),
    ("parallels", "Parallels"),
    ("qemu", "QEMU/KVM"),
    ("kvm", "QEMU/KVM"),
    ("openstack", "OpenStack"),
    ("microsoft corporation virtual machine", "Hyper-V"),
    ("hyper-v", "Hyper-V"),
    ("amazon ec2", "AWS Nitro (KVM)"),
    ("google compute engine", "Google Compute Engine (KVM)"),
]

_CONTAINER_MARKERS: list[tuple[str, str]] = [
    ("kubepods", "Kubernetes"),
    ("docker", "Docker"),
    ("libpod", "Podman"),
    ("podman", "Podman"),
    ("lxc", "LXC"),
    ("containerd", "containerd"),
    ("garden", "Cloud Foundry"),
    ("machine.slice", "systemd-nspawn"),
]


def _detect_systemd(runner: CommandRunner | None) -> tuple[str | None, str | None]:
    if runner is None or runner.which("systemd-detect-virt") is None:
        return None, None
    result = runner.run(["systemd-detect-virt"], timeout=5)
    if not result.ok:
        return None, None
    value = (result.stdout or "").strip().splitlines()
    kind = value[0].strip().lower() if value else "none"
    if kind in {"", "none"}:
        return None, None
    if kind in {
        "docker",
        "podman",
        "lxc",
        "lxc-libvirt",
        "systemd-nspawn",
        "container-other",
        "kubernetes",
        "openvz",
    }:
        return None, kind
    return kind, None


def _parse_cgroup_paths(text: str) -> dict[str, str]:
    paths: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        controllers, path = parts[1], parts[2]
        for controller in controllers.split(","):
            if controller:
                paths[controller] = path
    return paths


def _read_cgroup_limits(fs: HostFS, info: VirtualizationInfo) -> None:
    v2_cpu = fs.read_text("/sys/fs/cgroup/cpu.max")
    if v2_cpu:
        info.cgroup_version = info.cgroup_version or 2
        parts = v2_cpu.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                quota = float(parts[0])
                period = float(parts[1])
                if quota > 0 and period > 0:
                    info.cpu_quota_cores = round(quota / period, 2)
            except ValueError:
                pass
    else:
        paths = _parse_cgroup_paths(fs.read_text("/proc/self/cgroup") or "")
        cgroup_version = 2 if "0" in paths and paths.get("") is not None else 1
        if fs.exists("/sys/fs/cgroup/cgroup.controllers"):
            cgroup_version = 2
        info.cgroup_version = info.cgroup_version or cgroup_version
        if cgroup_version == 1:
            cpu_path = paths.get("cpu") or paths.get("cpuacct") or ""
            quota_text = fs.read_text(f"/sys/fs/cgroup/cpu{cpu_path}/cpu.cfs_quota_us")
            period_text = fs.read_text(f"/sys/fs/cgroup/cpu{cpu_path}/cpu.cfs_period_us")
            try:
                quota = float((quota_text or "").strip())
                period = float((period_text or "").strip())
                if quota > 0 and period > 0:
                    info.cpu_quota_cores = round(quota / period, 2)
            except ValueError:
                pass

    memory_max = fs.read_text("/sys/fs/cgroup/memory.max")
    if memory_max is None:
        paths = _parse_cgroup_paths(fs.read_text("/proc/self/cgroup") or "")
        mem_path = paths.get("memory") or ""
        memory_max = fs.read_text(f"/sys/fs/cgroup/memory{mem_path}/memory.limit_in_bytes")
    if memory_max:
        raw = memory_max.strip()
        if raw != "max":
            try:
                value = int(raw)
                # v1 reports a sentinel near 2**63 when unlimited.
                if 0 < value < 2**60:
                    info.memory_limit_gib = round(value / (1024**3), 2)
            except ValueError:
                pass

    cpuset = fs.read_text("/sys/fs/cgroup/cpuset.cpus.effective")
    if cpuset is None:
        cpuset = fs.read_text("/sys/fs/cgroup/cpuset/cpuset.effective_cpus")
    if cpuset and cpuset.strip() != "":
        info.cpuset_effective = cpuset.strip()


def _detect_container(
    fs: HostFS, runner: CommandRunner | None, environment: Mapping[str, str]
) -> str | None:
    if fs.exists("/.dockerenv"):
        return "Docker"
    if fs.exists("/run/.containerenv"):
        return "Podman"
    cgroup = fs.read_text("/proc/self/cgroup") or ""
    for marker, runtime in _CONTAINER_MARKERS:
        if marker in cgroup.lower():
            return runtime
    for var, runtime_name in (("container", None), ("KUBERNETES_SERVICE_HOST", "Kubernetes")):
        value = environment.get(var)
        if value:
            if runtime_name:
                return runtime_name
            lowered = value.lower()
            for marker, name in _CONTAINER_MARKERS:
                if marker in lowered:
                    return name
            return "container"
    _hv, container = _detect_systemd(runner)
    if container:
        return container.capitalize()
    return None


def _detect_hypervisor(
    fs: HostFS, platform: PlatformInfo, runner: CommandRunner | None
) -> tuple[str | None, str | None]:
    hv, container = _detect_systemd(runner)
    if hv:
        mapping = {
            "kvm": "KVM",
            "vmware": "VMware",
            "microsoft": "Hyper-V",
            "xen": "Xen",
            "oracle": "VirtualBox",
            "parallels": "Parallels",
            "qemu": "QEMU",
        }
        return mapping.get(hv, hv.capitalize()), "systemd-detect-virt"
    hv_type = (fs.read_text("/sys/hypervisor/type") or "").strip()
    if hv_type:
        return hv_type.capitalize(), "sys/hypervisor/type"
    haystack = " ".join(
        filter(
            None, [platform.manufacturer, platform.product, platform.version, platform.board_vendor]
        )
    ).lower()
    for marker, name in _HYPERVISOR_MARKERS:
        if marker in haystack:
            return name, "dmi"
    return None, None


def discover_virtualization(
    fs: HostFS,
    runner: CommandRunner | None = None,
    platform: PlatformInfo | None = None,
    *,
    environment: Mapping[str, str] | None = None,
) -> VirtualizationInfo:
    platform = platform or PlatformInfo()
    env = environment if environment is not None else os.environ
    info = VirtualizationInfo()
    hypervisor, hv_source = _detect_hypervisor(fs, platform, runner)
    info.hypervisor = hypervisor
    if hv_source:
        info.detection_sources.append(hv_source)
    container = _detect_container(fs, runner, env)
    info.container = container
    if container:
        info.detection_sources.append("container markers")
    info.cloud = platform.cloud_provider
    if info.cloud:
        info.detection_sources.append("dmi-cloud")

    cpuinfo = fs.read_text("/proc/cpuinfo") or ""
    if " hypervisor" in cpuinfo or "\thypervisor" in cpuinfo:
        info.detection_sources.append("cpuinfo-hypervisor-flag")
        if not hypervisor:
            info.hypervisor = "unknown hypervisor"
            info.hypervisor_vendor = "unknown"
    if fs.exists("/proc/xen"):
        info.detection_sources.append("/proc/xen")

    _read_cgroup_limits(fs, info)
    status = fs.read_text("/proc/self/status") or ""
    for line in status.splitlines():
        if line.startswith("Cpus_allowed_list:"):
            info.cpu_affinity = line.split(":", 1)[1].strip()
            break
    if info.cpuset_effective is None and info.cpu_affinity:
        info.cpuset_effective = info.cpu_affinity

    info.is_virtualized = bool(info.hypervisor or info.container)
    if info.hypervisor:
        info.notes.append(
            "This host is virtualized. Scores are not penalized, but the report shows a "
            "virtualization context and compares against the matched hardware class."
        )
    if info.container:
        info.notes.append(
            "Running inside a container: host load average and hardware inventory may include "
            "other tenants, and cgroup limits may restrict CPU and memory."
        )
    if info.cpu_quota_cores is not None:
        info.notes.append(
            f"CPU cgroup quota limits this workload to {info.cpu_quota_cores:g} cores"
        )
    if info.memory_limit_gib is not None:
        info.notes.append(f"Memory cgroup limit is {info.memory_limit_gib:g} GiB")
    if info.hypervisor:
        info.hypervisor_vendor = info.hypervisor_vendor or platform.manufacturer
    return info
