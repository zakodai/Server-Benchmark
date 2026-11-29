from __future__ import annotations

from svbench.benchmarks.cpu import _corpus, _hash_until, _prime_until, _sieve, _zlib_until
from svbench.benchmarks.cpu_extra import _json_corpus, _parse_perf_csv
from svbench.benchmarks.registry import select_benchmarks


def test_corpus_is_deterministic() -> None:
    first = _corpus(1024, compressible=False)
    second = _corpus(1024, compressible=False)
    assert first == second
    assert len(first) == 1024


def test_hash_workload_progresses() -> None:
    data = _corpus(1024 * 1024, compressible=False)
    total = _hash_until(0.02, data)
    assert total > 0


def test_zlib_workload_progresses() -> None:
    data = _corpus(256 * 1024, compressible=True)
    total = _zlib_until(0.02, data)
    assert total > 0


def test_prime_sieve_counts_known_primes() -> None:
    assert _sieve(10) == 4
    assert _sieve(100) == 25
    assert _sieve(2_000_000) == 148933
    assert _prime_until(0.01) > 0


def test_json_application_corpus_is_valid_json() -> None:
    import json

    text = _json_corpus()
    assert 7 * 1024 * 1024 < len(text) <= 8 * 1024 * 1024
    assert text.startswith("[")
    parsed = json.loads(text)
    assert isinstance(parsed, list) and parsed


def test_perf_csv_parse() -> None:
    text = (
        "12000000000,,cycles,1.50,100.00,,\n"
        "18000000000,,instructions,1.50,100.00,,\n"
        "1000000,,cache-misses,1.50,100.00,,\n"
        "2000000,,cache-references,1.50,100.00,,\n"
    )
    values = _parse_perf_csv(text)
    assert values["cycles"] == 12_000_000_000
    assert values["instructions"] == 18_000_000_000
    assert values["cache-misses"] == 1_000_000


def test_registry_selects_categories() -> None:
    cpu = select_benchmarks({"cpu"}, include_plugins=False)
    ids = {benchmark.id for benchmark in cpu}
    assert "cpu.builtin" in ids
    assert all(benchmark.category == "cpu" for benchmark in cpu)
    storage = select_benchmarks({"storage"}, include_plugins=False)
    assert any(b.category == "storage" for b in storage)
