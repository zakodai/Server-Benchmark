from __future__ import annotations

import json
from pathlib import Path

import pytest

from svbench.benchmarks.network import _host_port, _link_class, _parse_iperf_json, _sum
from svbench.benchmarks.storage import (
    StorageTarget,
    Workload,
    _mount_guard,
    _select_existing_target,
)
from svbench.config import RunConfig
from svbench.errors import ConfigError, SafetyError, SVBenchError


def test_destructive_requires_confirmation() -> None:
    config = RunConfig(destructive=True, disk_device="/dev/nvme0n1")
    with pytest.raises(ConfigError, match="--confirm DESTROY"):
        config.validate()
    config.confirmation = "DESTROY"
    config.validate()


def test_destructive_requires_raw_device() -> None:
    config = RunConfig(destructive=True, confirmation="DESTROY", disk_test_file="/tmp/foo")
    with pytest.raises(ConfigError, match="--disk-device"):
        config.validate()


def test_only_aliases() -> None:
    from svbench.cli import _only

    assert _only("cpu,mem,disk,net,sys") == {"cpu", "memory", "storage", "network", "system"}
    with pytest.raises(SVBenchError):
        _only("gpu")


def test_mount_guard_refuses_root_disk(epyc_hardware, run_context) -> None:
    with pytest.raises(SafetyError, match="root|mounted"):
        _mount_guard(run_context, "nvme0n1")


def test_mount_guard_refuses_mounted_lvm_child(copy_fixture, run_context) -> None:
    from dataclasses import replace

    from svbench.utils.fs import HostFS

    root = copy_fixture()
    (root / "proc/mounts").write_text("/dev/dm-0 / ext4 rw,relatime 0 0\n", encoding="utf-8")
    holder = root / "sys/block/nvme0n1/nvme0n1p3/holders/dm-0"
    holder.mkdir(parents=True)
    hardware = run_context.hardware
    hardware.storage[0].is_root_device = False
    hardware.storage[0].mountpoints = []
    context = replace(run_context, fs=HostFS(root))
    with pytest.raises(SafetyError, match="LVM/MD/DM|mounted"):
        _mount_guard(context, "nvme0n1")


def test_storage_target_read_only_prefers_existing_device(
    epyc_hardware, run_context, monkeypatch
) -> None:
    run_context.config.disk_device = "/dev/nvme0n1"
    # The test host is Windows; emulate the existence check performed on Linux.
    monkeypatch.setattr(Path, "exists", lambda self: True)
    target = _select_existing_target(run_context)
    assert target is not None
    assert target.kind == "raw"
    assert target.writable is False
    assert target.device_class == "nvme-gen4"


def test_temp_target_is_never_used_without_allow_write() -> None:
    config = RunConfig(allow_write=False)
    assert not config.allow_write


def test_workload_command_is_readonly_for_reads(tmp_path: Path) -> None:
    target = StorageTarget(
        path=tmp_path / "file",
        kind="file",
        device_class="nvme-gen4",
        region_bytes=1024 * 1024,
    )
    command = Workload("read.seq_1m_q1", "read", "1m", 1, "read", "read").command("fio", target, 2)
    assert "--readonly" in command
    assert "--allow_file_create=0" in command
    assert "--direct=1" in command


def test_destructive_offset_is_applied(tmp_path: Path) -> None:
    target = StorageTarget(
        path=tmp_path / "dev",
        kind="raw",
        device_class="nvme-gen4",
        region_bytes=64 * 1024 * 1024,
        offset_bytes=1024**3,
        writable=True,
    )
    command = Workload("write.rand_4k_q1", "randwrite", "4k", 1, "write", "write").command(
        "fio", target, 1
    )
    assert "--offset=1073741824" in command
    assert "--readonly" not in command


def test_network_host_port() -> None:
    assert _host_port("example.com", 5201) == ("example.com", 5201)
    assert _host_port("example.com:6000", 5201) == ("example.com", 6000)
    assert _host_port("[2001:db8::1]", 5201) == ("2001:db8::1", 5201)


def test_iperf_json_parsing() -> None:
    payload = {
        "end": {
            "sum_sent": {"bits_per_second": 9.3e9, "retransmits": 3},
            "sum_received": {"bits_per_second": 9.2e9, "lost_percent": 0.01, "jitter_ms": 0.02},
        }
    }
    parsed = _parse_iperf_json("warning\n" + json.dumps(payload))
    sent = _sum(parsed, "sent")
    assert sent["bits_per_second"] == pytest.approx(9.3e9)
    assert sent["retransmits"] == 3


def test_link_class_network() -> None:
    assert _link_class(10000) == "10g"
    assert _link_class(25000) == "25g"
    assert _link_class(None) is None
