"""DMI/SMBIOS platform, BIOS and BMC discovery (read-only)."""

from __future__ import annotations

import re
from typing import Any

from svbench.models import PlatformInfo
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_PLACEHOLDERS = {
    "",
    "to be filled by o.e.m.",
    "to be filled by oem",
    "not specified",
    "not applicable",
    "default string",
    "system serial number",
    "unknown",
    "none",
    "n/a",
}

_CHASSIS_TYPES = {
    1: "other",
    2: "unknown",
    3: "desktop",
    4: "low-profile desktop",
    5: "pizza box",
    6: "mini tower",
    7: "tower",
    8: "portable",
    9: "laptop",
    10: "notebook",
    11: "handheld",
    12: "docking station",
    13: "all-in-one",
    14: "sub-notebook",
    15: "space-saving",
    16: "lunch box",
    17: "main server chassis",
    18: "expansion chassis",
    19: "sub-chassis",
    20: "bus expansion chassis",
    21: "peripheral chassis",
    22: "storage chassis",
    23: "rack mount chassis",
    24: "sealed-case PC",
    25: "multi-system chassis",
    26: "compact PCI",
    27: "advanced TCA",
    28: "blade",
    29: "blade enclosure",
    30: "tablet",
    31: "convertible",
    32: "detachable",
    33: "IoT gateway",
    34: "embedded PC",
    35: "mini PC",
    36: "stick PC",
}

_CLOUD_MARKERS: list[tuple[str, str]] = [
    ("amazon", "AWS"),
    ("google", "Google Cloud"),
    ("microsoft corporation", "Azure"),
    ("microsoft", "Azure"),
    ("alibaba", "Alibaba Cloud"),
    ("oracle", "Oracle Cloud"),
    ("hetzner", "Hetzner"),
    ("ovh", "OVH"),
    ("digitalocean", "DigitalOcean"),
    ("linode", "Akamai/Linode"),
    ("vultr", "Vultr"),
    ("scaleway", "Scaleway"),
    ("equinix", "Equinix Metal"),
]


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(value.replace("\x00", " ").split()).strip()
    if text.lower() in _PLACEHOLDERS:
        return None
    return text[:300]


def _read_dmi_field(fs: HostFS, *names: str) -> str | None:
    for name in names:
        value = fs.read_text(f"/sys/class/dmi/id/{name}")
        if value is not None:
            cleaned = _clean(value)
            if cleaned:
                return cleaned
    return None


def detect_cloud(
    manufacturer: str | None, product: str | None, version: str | None = None
) -> str | None:
    haystack = " ".join(filter(None, [manufacturer, product, version])).lower()
    for marker, provider in _CLOUD_MARKERS:
        if marker in haystack:
            return provider
    return None


def _detect_bmc(
    fs: HostFS, runner: CommandRunner | None
) -> tuple[bool, str | None, bool, dict[str, Any]]:
    ipmi_nodes = fs.glob("/dev/ipmi*")
    sysfs_nodes = fs.glob("/sys/class/ipmi/ipmi*")
    present = bool(ipmi_nodes or sysfs_nodes)
    details: dict[str, Any] = {}
    bmc_type: str | None = None
    if present:
        bmc_type = "IPMI"
    if runner is not None and present:
        result = runner.run(["ipmitool", "mc", "info"], timeout=8)
        if result.ok:
            for line in result.stdout.splitlines():
                if ":" not in line:
                    continue
                key, raw_value = line.split(":", 1)
                key = key.strip().lower()
                value = _clean(raw_value)
                if not value:
                    continue
                if key == "manufacturer name":
                    details["manufacturer"] = value
                elif key == "product name":
                    details["product"] = value
                elif key == "firmware revision":
                    details["firmware"] = value
                elif key == "ipmi version":
                    details["ipmi_version"] = value
    if details:
        bmc_type = f"IPMI ({details.get('manufacturer', 'BMC')})"
    return present, bmc_type, bool(ipmi_nodes or sysfs_nodes), details


def discover_platform(fs: HostFS, runner: CommandRunner | None = None) -> PlatformInfo:
    platform = PlatformInfo(
        manufacturer=_read_dmi_field(fs, "sys_vendor", "board_vendor"),
        product=_read_dmi_field(fs, "product_name"),
        version=_read_dmi_field(fs, "product_version"),
        board_vendor=_read_dmi_field(fs, "board_vendor"),
        board_name=_read_dmi_field(fs, "board_name", "board_version"),
        bios_vendor=_read_dmi_field(fs, "bios_vendor"),
        bios_version=_read_dmi_field(fs, "bios_version"),
        bios_date=_read_dmi_field(fs, "bios_date"),
        serial=_read_dmi_field(fs, "product_serial", "board_serial", "chassis_serial"),
        uuid=_read_dmi_field(fs, "product_uuid"),
    )
    chassis_raw = fs.read_text("/sys/class/dmi/id/chassis_type")
    if chassis_raw:
        match = re.search(r"\d+", chassis_raw)
        if match:
            platform.chassis_type = _CHASSIS_TYPES.get(int(match.group()), f"type {match.group()}")
    platform.cloud_provider = detect_cloud(
        platform.manufacturer, platform.product, platform.version
    )
    present, bmc_type, ipmi_available, details = _detect_bmc(fs, runner)
    platform.bmc_present = present
    platform.bmc_type = bmc_type
    platform.ipmi_available = ipmi_available
    if details:
        platform.bmc_type = bmc_type
    return platform
