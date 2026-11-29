"""Curated decode tables.

These tables are intentionally small and cited.  Unknown hardware is reported
as unknown rather than guessed.  TDP values vary by SKU configuration and
vendor tuning; they are descriptive, never used in scoring.
"""

from __future__ import annotations

import re

# Name patterns take precedence over family/model because several Intel and AMD
# generations share CPUID families.  Each entry is (regex, microarchitecture).
_MODEL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # AMD EPYC server generations
    (re.compile(r"EPYC.*9[0-9]{2}5\b", re.I), "AMD Zen 5 (Turin)"),
    (re.compile(r"EPYC.*9[0-9]{2}4\b", re.I), "AMD Zen 4 (Genoa)"),
    (re.compile(r"EPYC.*8[0-9]{2}4\b", re.I), "AMD Zen 4c (Siena)"),
    (re.compile(r"EPYC.*97[0-9]{2}\b", re.I), "AMD Zen 4c (Bergamo)"),
    (re.compile(r"EPYC.*7[0-9]{2}3\b", re.I), "AMD Zen 3 (Milan)"),
    (re.compile(r"EPYC.*7[0-9]{2}2\b", re.I), "AMD Zen 2 (Rome)"),
    (re.compile(r"EPYC.*7[0-9]{2}1\b", re.I), "AMD Zen (Naples)"),
    # Intel Xeon Scalable generations. Each pattern is anchored to a concrete
    # model tier: broad substrings like "6" previously misclassified models.
    (re.compile(r"Xeon.*Silver.*42[0-9]{2}", re.I), "Intel Cascade Lake-SP"),
    (re.compile(r"Xeon.*Gold.*52[0-9]{2}", re.I), "Intel Cascade Lake-SP"),
    (re.compile(r"Xeon.*Gold.*62[0-9]{2}", re.I), "Intel Cascade Lake-SP"),
    (re.compile(r"Xeon.*Platinum.*82[0-9]{2}", re.I), "Intel Cascade Lake-SP"),
    (re.compile(r"Xeon.*Silver.*43[0-9]{2}", re.I), "Intel Ice Lake-SP"),
    (re.compile(r"Xeon.*Gold.*53[0-9]{2}", re.I), "Intel Ice Lake-SP"),
    (re.compile(r"Xeon.*Gold.*63[0-9]{2}", re.I), "Intel Ice Lake-SP"),
    (re.compile(r"Xeon.*Platinum.*83[0-9]{2}", re.I), "Intel Ice Lake-SP"),
    (re.compile(r"Xeon.*Silver.*44[0-9]{2}", re.I), "Intel Sapphire Rapids"),
    (re.compile(r"Xeon.*Gold.*54[0-9]{2}", re.I), "Intel Sapphire Rapids"),
    (re.compile(r"Xeon.*Gold.*64[0-9]{2}", re.I), "Intel Sapphire Rapids"),
    (re.compile(r"Xeon.*Platinum.*84[0-9]{2}", re.I), "Intel Sapphire Rapids"),
    (re.compile(r"Xeon.*Gold.*65[0-9]{2}", re.I), "Intel Emerald Rapids"),
    (re.compile(r"Xeon.*Platinum.*85[0-9]{2}", re.I), "Intel Emerald Rapids"),
    (re.compile(r"Xeon.*Platinum.*86[0-9]{2}", re.I), "Intel Emerald Rapids"),
    (
        re.compile(r"Xeon(?:\(R\)|\(TM\))?\s+6\d{3}[A-Z]?\b", re.I),
        "Intel Xeon 6 (unknown generation)",
    ),
    (re.compile(r"Xeon.*Scalable.*", re.I), "Intel Xeon Scalable (unknown generation)"),
    # Arm server cores
    (re.compile(r"Ampere.*Altra\s*Max", re.I), "Ampere Altra Max (Neoverse N1)"),
    (re.compile(r"Ampere.*Altra", re.I), "Ampere Altra (Neoverse N1)"),
    (re.compile(r"Neoverse[- ]N1", re.I), "Arm Neoverse N1"),
    (re.compile(r"Neoverse[- ]N2", re.I), "Arm Neoverse N2"),
    (re.compile(r"Neoverse[- ]V1", re.I), "Arm Neoverse V1 (Graviton3 class)"),
    (re.compile(r"Neoverse[- ]V2", re.I), "Arm Neoverse V2 (Graviton4 class)"),
    (re.compile(r"Graviton\s*3", re.I), "Arm Neoverse V1 (Graviton3 class)"),
    (re.compile(r"Graviton\s*4", re.I), "Arm Neoverse V2 (Graviton4 class)"),
    (re.compile(r"Altay|TaiShan", re.I), "Huawei TaiShan"),
    # Common client families useful for development and edge servers
    (re.compile(r"12th Gen Intel.*", re.I), "Intel Alder Lake"),
    (re.compile(r"13th Gen Intel.*", re.I), "Intel Raptor Lake"),
    (re.compile(r"14th Gen Intel.*", re.I), "Intel Raptor Lake Refresh"),
    (re.compile(r"AMD Ryzen.*7[0-9]{3}", re.I), "AMD Zen 3 (Vermeer)"),
    (re.compile(r"AMD Ryzen.*9[0-9]{3}", re.I), "AMD Zen 4 (Raphael)"),
]

# CPUID family/model fallbacks. Keyed by (vendor, family, base model).
_FAMILY_MODELS: dict[tuple[str, int, int], str] = {
    # Intel family 6
    ("intel", 6, 0x55): "Intel Skylake/Cascade Lake-SP",
    ("intel", 6, 0x6A): "Intel Ice Lake-SP",
    ("intel", 6, 0x6C): "Intel Ice Lake-SP",
    ("intel", 6, 0x8F): "Intel Sapphire Rapids",
    ("intel", 6, 0xCF): "Intel Emerald Rapids",
    ("intel", 6, 0xAD): "Intel Granite Rapids",
    ("intel", 6, 0x9E): "Intel Kaby/Coffee Lake",
    ("intel", 6, 0x97): "Intel Alder Lake",
    ("intel", 6, 0xB7): "Intel Raptor Lake",
    ("intel", 6, 0xBA): "Intel Raptor Lake Refresh",
    # AMD family 19h / 1Ah
    ("amd", 0x19, 0x00): "AMD Zen 3 (Milan)",
    ("amd", 0x19, 0x01): "AMD Zen 3 (Milan)",
    ("amd", 0x19, 0x10): "AMD Zen 4 (Genoa)",
    ("amd", 0x19, 0x11): "AMD Zen 4 (Genoa)",
    ("amd", 0x1A, 0x00): "AMD Zen 5 (Turin)",
    ("amd", 0x1A, 0x02): "AMD Zen 5 (Turin)",
    ("amd", 0x17, 0x00): "AMD Zen (Naples)",
    ("amd", 0x17, 0x30): "AMD Zen 2 (Rome)",
}

# Approximate default TDP in watts.  SKUs can be configured differently; this
# is informational and tagged as curated rather than measured.
_TDP_BY_PATTERN: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"EPYC.*9654", re.I), 360),
    (re.compile(r"EPYC.*9554", re.I), 360),
    (re.compile(r"EPYC.*9354", re.I), 280),
    (re.compile(r"EPYC.*9754", re.I), 360),
    (re.compile(r"EPYC.*9755", re.I), 500),
    (re.compile(r"EPYC.*9965", re.I), 500),
    (re.compile(r"EPYC.*7763", re.I), 280),
    (re.compile(r"EPYC.*7713", re.I), 225),
    (re.compile(r"EPYC.*7543", re.I), 225),
    (re.compile(r"Xeon.*8480\+", re.I), 350),
    (re.compile(r"Xeon.*8468", re.I), 350),
    (re.compile(r"Xeon.*8380", re.I), 270),
    (re.compile(r"Xeon.*6338", re.I), 205),
    (re.compile(r"Xeon.*8592\+", re.I), 350),
    (re.compile(r"Xeon.*6430", re.I), 360),
    (re.compile(r"Ampere.*Altra\s*Max.*128", re.I), 250),
    (re.compile(r"Ampere.*Altra\s*Max", re.I), 250),
    (re.compile(r"Ampere.*Altra", re.I), 180),
    (re.compile(r"Xeon.*Silver.*4216", re.I), 100),
    (re.compile(r"Xeon.*Silver.*42[0-9]{2}", re.I), 100),
]


def decode_microarchitecture(
    vendor: str, family: int | None, model: int | None, model_name: str
) -> tuple[str, str]:
    """Return ``(microarchitecture, source)`` using the strongest evidence."""
    for pattern, name in _MODEL_PATTERNS:
        if pattern.search(model_name):
            return name, "model-name-pattern"
    vendor_key = vendor.lower()
    if family is not None and model is not None:
        base = model & 0xF0 if vendor_key == "amd" else model
        for candidate in (model, base):
            found = _FAMILY_MODELS.get((vendor_key, family, candidate))
            if found:
                return found, "cpuid-family-model"
    if vendor_key == "genuineintel":
        return "Intel (unknown microarchitecture)", "vendor-only"
    if vendor_key == "authenticamd":
        return "AMD (unknown microarchitecture)", "vendor-only"
    if "arm" in vendor_key or "neoverse" in model_name.lower():
        return "Arm (unknown microarchitecture)", "vendor-only"
    return "unknown", "unavailable"


def lookup_tdp(model_name: str) -> tuple[float | None, str]:
    for pattern, watts in _TDP_BY_PATTERN:
        if pattern.search(model_name):
            return watts, "curated-v1"
    return None, "unknown"


def baseline_microarchitecture_family(microarchitecture: str) -> str:
    """Coarse family used for nearest-class baseline fallback."""
    name = microarchitecture.lower()
    if "turin" in name or "zen 5" in name:
        return "amd-zen5"
    if "genoa" in name or "bergamo" in name or "siena" in name or "zen 4" in name:
        return "amd-zen4"
    if "milan" in name or "zen 3" in name:
        return "amd-zen3"
    if "rome" in name or "zen 2" in name:
        return "amd-zen2"
    if "emerald" in name:
        return "intel-emerald-rapids"
    if "sapphire" in name:
        return "intel-sapphire-rapids"
    if "ice lake" in name:
        return "intel-ice-lake"
    if "skylake" in name or "cascade" in name:
        return "intel-skylake"
    if "alder" in name or "raptor" in name:
        return "intel-client-hybrid"
    if "neoverse n1" in name or "altra" in name:
        return "arm-neoverse-n1"
    if "neoverse n2" in name:
        return "arm-neoverse-n2"
    if "neoverse v1" in name:
        return "arm-neoverse-v1"
    if "neoverse v2" in name:
        return "arm-neoverse-v2"
    return "unknown"
