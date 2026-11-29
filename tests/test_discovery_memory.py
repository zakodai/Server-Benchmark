from __future__ import annotations

from helpers import EPYC, FakeRunner, result
from svbench.discovery.memory import discover_memory, parse_dmidecode_memory
from svbench.utils.fs import HostFS

DMIDECODE = """
Handle 0x0010, DMI type 16, 23 bytes
Physical Memory Array
\tMaximum Capacity: 4 TB
\tError Correction Type: Multi-bit ECC
\tNumber Of Devices: 32

Handle 0x0020, DMI type 17, 92 bytes
Memory Device
\tSize: 32 GB
\tLocator: CPU0_DIMM_A1
\tType: DDR5
\tSpeed: 4800 MT/s
\tConfigured Memory Speed: 4800 MT/s
\tManufacturer: Micron
\tPart Number: MTC20F2085S1RC48BA1
\tRank: 2 Rank

Handle 0x0021, DMI type 17, 92 bytes
Memory Device
\tSize: 32 GB
\tLocator: CPU0_DIMM_B1
\tType: DDR5
\tSpeed: 4800 MT/s
\tConfigured Memory Speed: 4800 MT/s
\tManufacturer: Micron
\tPart Number: MTC20F2085S1RC48BA1
\tRank: 2 Rank
"""


def test_parse_dmidecode_memory() -> None:
    modules, array = parse_dmidecode_memory(DMIDECODE)
    populated = [m for m in modules if m.size_gib]
    assert len(populated) == 2
    assert populated[0].memory_type == "DDR5"
    assert populated[0].speed_mts == 4800
    assert populated[0].size_gib == 32
    assert array["slots_total"] == "32"
    assert "ECC" in array["error_correction"]


def test_discover_memory_with_smbios() -> None:
    runner = FakeRunner(
        available={"dmidecode"},
        responses={"dmidecode": result(["dmidecode"], DMIDECODE)},
    )
    memory = discover_memory(HostFS(EPYC), runner)
    assert memory.total_gib == 125.0
    assert memory.memory_type == "DDR5"
    assert memory.speed_mts == 4800
    assert memory.slots_populated == 2
    assert memory.slots_total == 32
    assert memory.ecc is True
    assert memory.channels == 2
    assert [node.node_id for node in memory.numa] == [0, 1]
    assert memory.hugepages_total == 16
    assert memory.swap_gib == 8


def test_discover_memory_without_dmidecode_warns() -> None:
    memory = discover_memory(HostFS(EPYC), FakeRunner())
    assert memory.total_gib == 125.0
    assert any("SMBIOS" in w for w in memory.warnings)
    assert memory.speed_mts is None
