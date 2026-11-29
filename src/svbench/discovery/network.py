"""NIC, driver, link and offload discovery."""

from __future__ import annotations

import re
from pathlib import Path

from svbench.logging_utils import get_logger
from svbench.models import NetworkDevice
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)


def _parse_pcie_gen(text: str | None) -> int | None:
    if not text:
        return None
    match = re.search(r"([0-9.]+)\s*GT/s", text)
    if not match:
        return None
    speed = float(match.group(1))
    for threshold, gen in ((2.5, 1), (5.0, 2), (8.0, 3), (16.0, 4), (32.0, 5), (64.0, 6)):
        if abs(speed - threshold) < 0.1:
            return gen
    return None


def _lspci_map(runner: CommandRunner | None) -> dict[str, tuple[str, str, str]]:
    """Map PCI slot -> (class, vendor, device) from lspci -mm."""
    if runner is None or runner.which("lspci") is None:
        return {}
    result = runner.run(["lspci", "-D", "-mm"], timeout=10)
    if not result.ok:
        return {}
    mapping: dict[str, tuple[str, str, str]] = {}
    for line in result.stdout.splitlines():
        parts = re.findall(r'"([^"]*)"', line)
        slot = line.split(" ", 1)[0].strip()
        if len(parts) >= 3 and slot:
            mapping[slot] = (parts[0], parts[1], parts[2])
    return mapping


def _parse_ethtool_info(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            values[key.strip().lower()] = value.strip()
    return values


def _parse_offloads(text: str) -> dict[str, bool]:
    offloads: dict[str, bool] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key in {"Features", "rx-checksumming", "tx-checksumming"} or key.endswith(
            "segmentation"
        ):
            offloads[key] = value.strip().startswith("on")
    return offloads


def _parse_supported_modes(text: str) -> list[str]:
    modes: list[str] = []
    capture = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("supported link modes:"):
            capture = True
            value = stripped.split(":", 1)[1].strip()
            if value:
                modes.extend(part.strip() for part in value.split() if part.strip())
            continue
        if capture:
            if not stripped or ":" in stripped:
                break
            modes.extend(part.strip() for part in stripped.split() if part.strip())
    return modes[:20]


def _slot_from_path(path: str | None) -> str | None:
    if not path:
        return None
    match = re.search(r"([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7])", path)
    return match.group(1) if match else None


def discover_network(fs: HostFS, runner: CommandRunner | None = None) -> list[NetworkDevice]:
    devices: list[NetworkDevice] = []
    pci = _lspci_map(runner)
    names = [name for name in fs.listdir("/sys/class/net") if name != "lo"]
    for name in sorted(names):
        base = f"/sys/class/net/{name}"
        real = fs.realpath(base)
        virtual = bool(real and "/devices/virtual/" in real)
        speed_text = (fs.read_text(f"{base}/speed") or "").strip()
        speed_mbps: int | None = None
        try:
            speed_mbps = (
                int(float(speed_text))
                if speed_text and speed_text not in {"-1", "Unknown!"}
                else None
            )
        except ValueError:
            speed_mbps = None
        mtu = fs.read_int(f"{base}/mtu")
        pci_slot = _slot_from_path(fs.realpath(f"{base}/device"))
        pcie_gen = _parse_pcie_gen(fs.read_text(f"{base}/device/current_link_speed"))
        width_text = fs.read_text(f"{base}/device/current_link_width") or ""
        width_match = re.search(r"(\d+)", width_text)
        pcie_lanes = int(width_match.group(1)) if width_match else None
        driver = None
        driver_link = fs.readlink(f"{base}/device/driver")
        if driver_link:
            driver = Path(driver_link).name
        model: str | None = None
        if pci_slot and pci_slot in pci:
            _cls, vendor_name, device_name = pci[pci_slot]
            model = f"{vendor_name} {device_name}".strip() or None
        if model is None:
            model = (fs.read_text(f"{base}/device/device") or "").strip() or None

        ethtool_info: dict[str, str] = {}
        offloads: dict[str, bool] = {}
        modes: list[str] = []
        if runner is not None and runner.which("ethtool") is not None and not virtual:
            result = runner.run(["ethtool", "-i", name], timeout=10)
            if result.ok:
                ethtool_info = _parse_ethtool_info(result.stdout)
                driver = ethtool_info.get("driver", driver)
                if model is None and ethtool_info.get("bus-info"):
                    slot = _slot_from_path(ethtool_info["bus-info"])
                    if slot and slot in pci:
                        _cls, vendor_name, device_name = pci[slot]
                        model = f"{vendor_name} {device_name}"
            result = runner.run(["ethtool", "-k", name], timeout=10)
            if result.ok:
                offloads = _parse_offloads(result.stdout)
            result = runner.run(["ethtool", name], timeout=10)
            if result.ok:
                modes = _parse_supported_modes(result.stdout)
                speed_match = re.search(r"Speed:\s*(\d+)\s*Mb/s", result.stdout)
                if speed_match and speed_mbps is None:
                    speed_mbps = int(speed_match.group(1))

        device = NetworkDevice(
            name=name,
            model=model,
            driver=driver,
            mac=(fs.read_text(f"{base}/address") or "").strip() or None,
            state=(fs.read_text(f"{base}/operstate") or "").strip() or None,
            speed_mbps=speed_mbps,
            duplex=(fs.read_text(f"{base}/duplex") or "").strip() or None,
            mtu=mtu,
            pci_address=pci_slot,
            pcie_gen=pcie_gen,
            pcie_lanes=pcie_lanes,
            virtual=virtual,
            offloads=offloads,
            link_modes=modes,
            is_loopback=False,
        )
        devices.append(device)
    devices.sort(key=lambda d: (d.virtual, -(d.speed_mbps or 0), d.name))
    return devices
