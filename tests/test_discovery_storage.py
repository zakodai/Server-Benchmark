from __future__ import annotations

import json

from helpers import EPYC, FakeRunner, result
from svbench.discovery.storage import discover_storage
from svbench.models import HealthStatus
from svbench.utils.fs import HostFS

LSBLK = {
    "blockdevices": [
        {
            "name": "nvme0n1",
            "kname": "nvme0n1",
            "type": "disk",
            "size": 1920383410 * 2,
            "rota": False,
            "tran": "nvme",
            "model": "Dell Ent NVMe PM9A3 1.92TB",
            "serial": "S6BANX0R123456",
            "fstype": None,
            "mountpoint": None,
            "mountpoints": [None],
            "children": [
                {
                    "name": "nvme0n1p1",
                    "kname": "nvme0n1p1",
                    "type": "part",
                    "size": 512 * 1024 * 1024,
                    "rota": False,
                    "tran": "nvme",
                    "fstype": "vfat",
                    "mountpoint": "/boot/efi",
                    "mountpoints": ["/boot/efi"],
                },
                {
                    "name": "nvme0n1p2",
                    "kname": "nvme0n1p2",
                    "type": "part",
                    "size": 1919 * 1024**3,
                    "rota": False,
                    "tran": "nvme",
                    "fstype": "ext4",
                    "mountpoint": "/",
                    "mountpoints": ["/"],
                },
            ],
        }
    ]
}

SMART = json.dumps(
    {
        "smart_status": {"passed": True},
        "temperature": {"current": 39},
        "power_on_time": {"hours": 1234},
        "nvme_smart_health_information_log": {"percentage_used": 3, "media_errors": 0},
    }
)


def test_discover_storage_nvme_and_mounts() -> None:
    runner = FakeRunner(
        available={"smartctl", "lsblk"},
        responses={
            "lsblk": result(["lsblk"], json.dumps(LSBLK)),
            "smartctl": result(["smartctl"], SMART),
        },
    )
    disks = discover_storage(HostFS(EPYC), runner)
    assert len(disks) == 1
    disk = disks[0]
    assert disk.name == "nvme0n1"
    assert disk.device_class == "nvme-gen4"
    assert disk.transport == "nvme"
    assert disk.pcie_gen == 4
    assert disk.pcie_lanes == 4
    assert disk.is_root_device is True
    assert "/" in disk.mountpoints
    assert disk.filesystems == ["ext4", "vfat"]
    assert disk.smart.status == HealthStatus.OK
    assert disk.smart.temperature_c == 39


def test_smart_failure_is_reflected() -> None:
    runner = FakeRunner(
        available={"smartctl"},
        responses={
            "smartctl": result(
                ["smartctl"],
                json.dumps({"smart_status": {"passed": False}, "temperature": {"current": 71}}),
            )
        },
    )
    disks = discover_storage(HostFS(EPYC), runner)
    assert disks[0].smart.status == HealthStatus.FAILING
    assert disks[0].smart.temperature_c == 71


def test_storage_works_without_optional_tools() -> None:
    disks = discover_storage(HostFS(EPYC), FakeRunner())
    assert disks
    assert disks[0].device_class == "nvme-gen4"
    assert disks[0].smart.status == HealthStatus.UNKNOWN
