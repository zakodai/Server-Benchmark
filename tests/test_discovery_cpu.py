from __future__ import annotations

from pathlib import Path

from helpers import EPYC, FakeRunner
from svbench.discovery.cpu import discover_cpu, parse_cpuinfo
from svbench.utils.fs import HostFS


def test_parse_cpuinfo_blocks() -> None:
    text = "processor: 0\nmodel name: Test CPU\n\nprocessor: 1\nmodel name: Test CPU\n"
    blocks = parse_cpuinfo(text)
    assert len(blocks) == 2
    assert blocks[0]["model name"] == "Test CPU"


def test_discover_epyc_cpu() -> None:
    cpu = discover_cpu(HostFS(EPYC), FakeRunner())
    assert "EPYC 9654" in cpu.model
    assert cpu.vendor == "AuthenticAMD"
    assert "Zen 4" in cpu.microarchitecture
    assert cpu.sockets == 2
    assert cpu.physical_cores == 8
    assert cpu.cores_per_socket == 4
    assert cpu.logical_threads == 8
    assert cpu.base_mhz == 2400
    assert cpu.max_mhz == 3700
    assert cpu.governor == "performance"
    assert cpu.turbo_enabled is True
    assert cpu.features["avx2"] is True
    assert cpu.features["avx512"] is True
    assert cpu.features["sha_ni"] is True
    assert cpu.features["sve"] is False
    assert cpu.caches.l3_kib == 64 * 1024
    assert [node.node_id for node in cpu.numa_nodes] == [0, 1]
    assert cpu.tdp_w == 360
    assert cpu.tdp_source == "curated-v1"


def test_missing_cpu_files_are_reported() -> None:
    cpu = discover_cpu(HostFS(Path("/definitely/not/here")), FakeRunner())
    assert cpu.model == "Unknown CPU"
    assert cpu.warnings
    assert cpu.topology_confidence == "low"


def test_unknown_model_falls_back() -> None:
    from svbench.discovery.tables import decode_microarchitecture

    name, source = decode_microarchitecture("GenuineIntel", 6, 0xAA, "Mystery CPU")
    assert "unknown" in name.lower()
    assert source in {"vendor-only", "cpuid-family-model"}


def test_xeon_model_generations_do_not_overmatch() -> None:
    from svbench.discovery.tables import decode_microarchitecture

    cases = {
        "Intel(R) Xeon(R) Silver 4216 CPU @ 2.10GHz": "Cascade Lake",
        "Intel(R) Xeon(R) Gold 6338 CPU @ 2.00GHz": "Ice Lake",
        "Intel(R) Xeon(R) Platinum 8480+": "Sapphire Rapids",
        "Intel(R) Xeon(R) Platinum 8592+": "Emerald Rapids",
        "Intel(R) Xeon(R) 6716P": "Xeon 6",
    }
    for model, expected in cases.items():
        name, _source = decode_microarchitecture("GenuineIntel", 6, 0x55, model)
        assert expected in name, (model, name)
