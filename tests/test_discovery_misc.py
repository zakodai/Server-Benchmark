from __future__ import annotations

from helpers import EPYC, FakeRunner, result
from svbench.discovery.network import discover_network
from svbench.discovery.osinfo import discover_os, parse_os_release
from svbench.discovery.platform import discover_platform
from svbench.discovery.thermal import discover_thermal, thermal_snapshot
from svbench.discovery.virtualization import discover_virtualization
from svbench.utils.fs import HostFS


def test_platform_dmi() -> None:
    platform = discover_platform(HostFS(EPYC), FakeRunner())
    assert platform.manufacturer == "Dell Inc."
    assert platform.product == "PowerEdge R7625"
    assert platform.bios_version == "2.1.3"
    assert platform.chassis_type == "rack mount chassis"
    assert platform.cloud_provider is None


def test_network_sysfs() -> None:
    devices = discover_network(HostFS(EPYC), FakeRunner())
    assert [d.name for d in devices] == ["eth0", "eth1"]
    eth0 = devices[0]
    assert eth0.speed_mbps == 25000
    assert eth0.duplex == "full"
    assert eth0.mtu == 1500
    assert eth0.pcie_gen == 4
    assert eth0.pcie_lanes == 8


def test_thermal_package_and_critical() -> None:
    thermal = discover_thermal(HostFS(EPYC), FakeRunner())
    assert thermal.package_temp_c == 45
    assert thermal.critical_temp_c == 100  # CPU sensor, not the NVMe 85 C sensor
    assert thermal.thermal_throttle_events == 0
    sample = thermal_snapshot(HostFS(EPYC), 1.5)
    assert sample.package_temp_c == 45
    assert sample.elapsed_s == 1.5


def test_os_release_and_sysctls() -> None:
    info = discover_os(HostFS(EPYC), FakeRunner())
    assert "Ubuntu" in info.distro
    assert info.kernel == "6.8.0-45-generic"
    assert info.sysctls["net.ipv4.tcp_congestion_control"] == "bbr"
    assert info.sysctls["vm.swappiness"] == "10"
    assert info.boot_time is not None
    assert info.uptime_s == 123456.78
    assert info.loadavg == (0.12, 0.09, 0.05)


def test_parse_os_release() -> None:
    parsed = parse_os_release('NAME="Debian GNU/Linux"\nVERSION_ID="12"\n')
    assert parsed["NAME"] == "Debian GNU/Linux"
    assert parsed["VERSION_ID"] == "12"


def test_virtualization_container_cgroups(copy_fixture) -> None:
    root = copy_fixture()
    (root / ".dockerenv").write_text("", encoding="utf-8")
    (root / "proc/self/cgroup").write_text("0::/docker/abc123\n", encoding="utf-8")
    (root / "sys/fs/cgroup/cpu.max").write_text("800000 100000\n", encoding="utf-8")
    (root / "sys/fs/cgroup/memory.max").write_text(str(16 * 1024**3) + "\n", encoding="utf-8")
    (root / "sys/fs/cgroup/cpuset.cpus.effective").write_text("0-3\n", encoding="utf-8")
    info = discover_virtualization(HostFS(root), FakeRunner())
    assert info.container == "Docker"
    assert info.cpu_quota_cores == 8
    assert info.memory_limit_gib == 16
    assert info.cpuset_effective == "0-3"
    assert info.is_virtualized is True


def test_virtualization_hypervisor_via_systemd() -> None:
    runner = FakeRunner(
        available={"systemd-detect-virt"},
        responses={"systemd-detect-virt": result(["systemd-detect-virt"], "kvm\n")},
    )
    info = discover_virtualization(HostFS(EPYC), runner)
    assert info.hypervisor == "KVM"
    assert info.cpu_quota_cores is None


def test_platform_detects_cloud() -> None:
    from svbench.discovery.platform import detect_cloud

    assert detect_cloud("Amazon EC2", "m7i.metal-24xl") == "AWS"
    assert detect_cloud("Dell Inc.", "PowerEdge") is None
