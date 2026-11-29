"""Block-device, filesystem and SMART discovery (read-only)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from svbench.logging_utils import get_logger
from svbench.models import HealthStatus, SmartInfo, StorageDevice
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)

_SKIP_DISK = re.compile(r"^(loop|ram|zram|fd|sr|mtdblock|nbd)\d+$")
_PARTITION_RE = re.compile(r"^(?P<disk>.+?)(?:p)?\d+$")


def _read_link_speed(gt_per_second: float) -> int | None:
    for threshold, gen in ((2.5, 1), (5.0, 2), (8.0, 3), (16.0, 4), (32.0, 5), (64.0, 6)):
        if abs(gt_per_second - threshold) < 0.1:
            return gen
    return None


def _parse_pcie_speed(text: str | None) -> int | None:
    if not text:
        return None
    match = re.search(r"([0-9.]+)\s*GT/s", text)
    if not match:
        return None
    return _read_link_speed(float(match.group(1)))


def _parse_size_bytes(text: str | None) -> int | None:
    if text is None:
        return None
    value = text.strip()
    if not value or not value.isdigit():
        return None
    return int(value)


def _parse_mounts(text: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        source, mountpoint, fstype, options = parts[:4]
        source = (
            source.replace("\\040", " ")
            .replace("\\011", "\t")
            .replace("\\012", "\n")
            .replace("\\134", "\\")
        )
        entries.append(
            {"source": source, "mountpoint": mountpoint, "fstype": fstype, "options": options}
        )
    return entries


def _base_device(source: str) -> str | None:
    if source.startswith("/dev/"):
        return source[5:]
    return None


def _partition_parent(name: str) -> str | None:
    match = _PARTITION_RE.match(name)
    if not match:
        return None
    candidate = match.group("disk")
    if candidate.startswith("nvme") and candidate.endswith("n"):
        return candidate[:-1]
    return candidate


def _find_up(fs: HostFS, start: str, filename: str, max_depth: int = 7) -> str | None:
    current = start.rstrip("/")
    for _ in range(max_depth):
        candidate = f"{current}/{filename}"
        if fs.exists(candidate):
            return fs.read_text(candidate)
        if current in {"", "/", "/sys", "/sys/devices"}:
            break
        current = current.rsplit("/", 1)[0] or "/"
    return None


def _scheduler(fs: HostFS, name: str) -> str | None:
    text = fs.read_text(f"/sys/block/{name}/queue/scheduler")
    if not text:
        return None
    active = re.search(r"\[([^\]]+)\]", text)
    return active.group(1) if active else text.strip().split()[0] if text.strip() else None


def _is_virtual_path(real: str | None) -> bool:
    if not real:
        return False
    lowered = real.lower()
    return any(token in lowered for token in ("/virtual/", "/virtio", "xen", "vmware", "hyperv"))


def _smart_info(runner: CommandRunner | None, name: str, *, enabled: bool = True) -> SmartInfo:
    info = SmartInfo()
    if not enabled or runner is None or runner.which("smartctl") is None:
        return info
    result = runner.run(["smartctl", "-H", "-i", "-A", "-j", f"/dev/{name}"], timeout=20)
    if not result.stdout.strip():
        info.details["error"] = result.error or (
            result.stderr.strip()[-300:] if result.stderr else "no output"
        )
        return info
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        info.details["error"] = "smartctl returned non-JSON output"
        return info
    if not isinstance(data, dict):
        return info
    info.source = "smartctl"
    status = data.get("smart_status", {})
    passed = status.get("passed") if isinstance(status, dict) else None
    if passed is True:
        info.status = HealthStatus.OK
    elif passed is False:
        info.status = HealthStatus.FAILING
    temperature = data.get("temperature", {})
    if isinstance(temperature, dict) and isinstance(temperature.get("current"), int | float):
        info.temperature_c = float(temperature["current"])
    power_hours = data.get("power_on_time", {})
    if isinstance(power_hours, dict) and isinstance(power_hours.get("hours"), int):
        info.power_on_hours = power_hours["hours"]
    nvme = data.get("nvme_smart_health_information_log", {})
    if isinstance(nvme, dict):
        if isinstance(nvme.get("percentage_used"), int | float):
            info.percentage_used = float(nvme["percentage_used"])
        if isinstance(nvme.get("media_errors"), int):
            info.media_errors = nvme["media_errors"]
        if isinstance(nvme.get("temperature"), int | float) and info.temperature_c is None:
            info.temperature_c = float(nvme["temperature"])
    attributes = data.get("ata_smart_attributes", {})
    if isinstance(attributes, dict):
        for attr in (
            attributes.get("table", []) if isinstance(attributes.get("table"), list) else []
        ):
            if not isinstance(attr, dict):
                continue
            attr_name = str(attr.get("name", "")).lower()
            raw = attr.get("raw", {})
            value = raw.get("value") if isinstance(raw, dict) else None
            if attr_name == "reallocated_sector_ct" and isinstance(value, int):
                info.reallocated_sectors = value
            elif attr_name in {"media_wearout_indicator"} and isinstance(value, int):
                info.details["wearout_raw"] = value
            elif attr_name == "current_pending_sector" and isinstance(value, int):
                info.details["pending_sectors"] = value
            elif attr_name == "offline_uncorrectable" and isinstance(value, int):
                info.details["offline_uncorrectable"] = value
    messages = data.get("smartctl", {}).get("messages", [])
    if isinstance(messages, list) and messages:
        info.details["messages"] = [m.get("string", "") for m in messages if isinstance(m, dict)][
            :5
        ]
    return info


@dataclass
class _LsblkRecord:
    name: str
    parent: str | None = None
    disk_root: str | None = None
    mountpoints: list[str] = field(default_factory=list)
    filesystems: list[str] = field(default_factory=list)
    size: int | None = None
    model: str | None = None
    serial: str | None = None
    transport: str | None = None
    rotational: bool | None = None


def _parse_lsblk(data: dict[str, Any]) -> dict[str, _LsblkRecord]:
    records: dict[str, _LsblkRecord] = {}
    devices = data.get("blockdevices", [])
    if not isinstance(devices, list):
        return records

    def walk(node: dict[str, Any], parent: str | None, disk_root: str | None) -> None:
        name = str(node.get("name") or node.get("kname") or "")
        if not name:
            return
        is_disk = str(node.get("type", "")) == "disk"
        root = name if is_disk else disk_root
        record = _LsblkRecord(
            name=name,
            parent=parent,
            disk_root=root,
            size=node.get("size") if isinstance(node.get("size"), int) else None,
            model=node.get("model") if isinstance(node.get("model"), str) else None,
            serial=node.get("serial") if isinstance(node.get("serial"), str) else None,
            transport=node.get("tran") if isinstance(node.get("tran"), str) else None,
            rotational=node.get("rota") if isinstance(node.get("rota"), bool) else None,
        )
        mounts = node.get("mountpoints")
        if isinstance(mounts, list):
            record.mountpoints.extend(m for m in mounts if isinstance(m, str) and m)
        single_mount = node.get("mountpoint")
        if (
            isinstance(single_mount, str)
            and single_mount
            and single_mount not in record.mountpoints
        ):
            record.mountpoints.append(single_mount)
        fstype = node.get("fstype")
        if isinstance(fstype, str) and fstype:
            record.filesystems.append(fstype)
        records[name] = record
        children = node.get("children")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    walk(child, name, root)

    for device in devices:
        if isinstance(device, dict):
            walk(device, None, None)
    return records


def _collect_lsblk(runner: CommandRunner | None) -> dict[str, _LsblkRecord]:
    if runner is None or runner.which("lsblk") is None:
        return {}
    base = [
        "lsblk",
        "-J",
        "-b",
        "-o",
        "NAME,KNAME,TYPE,SIZE,ROTA,TRAN,MODEL,SERIAL,FSTYPE,MOUNTPOINT,MOUNTPOINTS",
    ]
    result = runner.run(base, timeout=20)
    if not result.ok:
        # Older lsblk lacks MOUNTPOINTS.
        result = runner.run([a for a in base if a != "MOUNTPOINTS"], timeout=20)
        if not result.ok:
            return {}
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {}
    return _parse_lsblk(data) if isinstance(data, dict) else {}


def _type_and_transport(
    fs: HostFS, name: str, real: str | None, rotational: bool | None, lsblk: _LsblkRecord | None
) -> tuple[str, str]:
    lowered = (real or "").lower()
    if name.startswith("nvme") or "nvme" in lowered:
        return "nvme", "nvme"
    if name.startswith("vd") or "virtio" in lowered:
        return "virtual", "virtio"
    if name.startswith("xvd") or _is_virtual_path(real):
        return "virtual", "virtual"
    if "usb" in lowered:
        return "usb", "usb"
    if "sas" in lowered:
        return "hdd" if rotational else "ssd", "sas"
    if "ata" in lowered or name.startswith("sd"):
        if rotational:
            return "hdd", "sata"
        return "ssd", "sata"
    if name.startswith(("dm-", "md")):
        return "virtual", "device-mapper" if name.startswith("dm-") else "raid"
    if lsblk and lsblk.transport:
        if lsblk.transport == "nvme":
            return "nvme", "nvme"
        return ("hdd" if rotational else "ssd"), lsblk.transport
    if rotational:
        return "hdd", "unknown"
    return "ssd" if name.startswith("sd") else "unknown", "unknown"


def discover_storage(
    fs: HostFS,
    runner: CommandRunner | None = None,
    *,
    include_smart: bool = True,
    max_smart_devices: int = 8,
) -> list[StorageDevice]:
    lsblk_records = _collect_lsblk(runner)
    mounts = _parse_mounts(fs.read_text("/proc/mounts") or "")
    root_mount = next((m for m in mounts if m["mountpoint"] == "/"), None)
    root_source_base = _base_device(root_mount["source"]) if root_mount else None
    devices: list[StorageDevice] = []

    names = [name for name in fs.listdir("/sys/block") if not _SKIP_DISK.match(name)]
    # If sysfs is unavailable (containers, fixtures), fall back to lsblk disks.
    if not names and lsblk_records:
        names = [n for n, r in lsblk_records.items() if r.parent is None]
    smart_budget = max_smart_devices

    for name in sorted(names):
        base_path = f"/sys/block/{name}"
        record = lsblk_records.get(name)
        device_real = fs.realpath(base_path)
        model = (fs.read_text(f"{base_path}/device/model") or "").strip() or (
            record.model.strip() if record and record.model else "Unknown"
        )
        vendor = (fs.read_text(f"{base_path}/device/vendor") or "").strip() or None
        serial = (fs.read_text(f"{base_path}/device/serial") or "").strip() or (
            record.serial if record and record.serial else None
        )
        firmware = (
            fs.read_text(f"{base_path}/device/rev")
            or fs.read_text(f"{base_path}/device/firmware_rev")
            or ""
        ).strip() or None
        rotational_raw = fs.read_text(f"{base_path}/queue/rotational")
        rotational = None if rotational_raw is None else rotational_raw.strip() == "1"
        if rotational is None and record and record.rotational is not None:
            rotational = record.rotational
        logical_sector = fs.read_int(f"{base_path}/queue/logical_block_size", 512) or 512
        physical_sector = fs.read_int(f"{base_path}/queue/physical_block_size")
        size_sectors = fs.read_int(f"{base_path}/size")
        size_bytes = (
            size_sectors * logical_sector
            if size_sectors is not None
            else (record.size if record else None)
        )
        device_type, transport = _type_and_transport(fs, name, device_real, rotational, record)
        if name.startswith(("dm-", "md")):
            device_type = "virtual"
        virtual = (
            transport in {"virtio", "virtual", "device-mapper", "raid"} or device_type == "virtual"
        )

        # PCIe link: ascend from the controller to find link attributes.
        pcie_gen = None
        pcie_lanes = None
        pcie_speed_text = _find_up(fs, f"{base_path}/device", "current_link_speed")
        pcie_width_text = _find_up(fs, f"{base_path}/device", "current_link_width")
        if pcie_speed_text:
            pcie_gen = _parse_pcie_speed(pcie_speed_text)
        if pcie_width_text:
            match = re.search(r"(\d+)", pcie_width_text)
            if match:
                pcie_lanes = int(match.group(1))
        link_speed = (
            pcie_speed_text.strip()
            if pcie_speed_text
            else ("SATA" if transport == "sata" else None)
        )

        mountpoints: list[str] = []
        filesystems: list[str] = []
        options: list[str] = []
        for _record_name, record_info in lsblk_records.items():
            if record_info.disk_root != name:
                continue
            for mountpoint in record_info.mountpoints:
                if mountpoint and mountpoint not in mountpoints:
                    mountpoints.append(mountpoint)
            for fstype in record_info.filesystems:
                if fstype and fstype not in filesystems:
                    filesystems.append(fstype)
        if not mountpoints:
            # Fall back to /proc/mounts prefix matching for partitioned devices.
            for mount in mounts:
                base = _base_device(mount["source"])
                if not base:
                    continue
                if base == name or (
                    base.startswith(name) and re.fullmatch(r"p?\d+[a-z]?", base[len(name) :])
                ):
                    if mount["mountpoint"] not in mountpoints:
                        mountpoints.append(mount["mountpoint"])
                    if mount["fstype"] not in filesystems:
                        filesystems.append(mount["fstype"])
        for mount in mounts:
            base = _base_device(mount["source"])
            if not base:
                continue
            if (root_source_base and (base in (root_source_base, name))) or mount[
                "mountpoint"
            ] in mountpoints:
                options.extend(o for o in mount["options"].split(",") if o and o not in options)
        is_root = False
        if root_source_base:
            is_root = root_source_base == name or (
                root_source_base.startswith(name)
                and re.fullmatch(r"p?\d+[a-z]?", root_source_base[len(name) :]) is not None
            )
        if "/" in mountpoints:
            is_root = True

        smart = SmartInfo()
        if include_smart and smart_budget > 0 and not virtual:
            smart = _smart_info(runner, name, enabled=True)
            smart_budget -= 1

        device = StorageDevice(
            name=name,
            model=" ".join(model.split()) or "Unknown",
            vendor=vendor,
            serial=serial,
            firmware=firmware,
            size_bytes=size_bytes,
            device_type=device_type,
            transport=transport,
            rotational=rotational,
            sector_logical=logical_sector,
            sector_physical=physical_sector,
            scheduler=_scheduler(fs, name),
            pcie_gen=pcie_gen,
            pcie_lanes=pcie_lanes,
            link_speed=link_speed,
            mountpoints=sorted(mountpoints),
            filesystems=sorted(set(filesystems)),
            mount_options=options,
            is_root_device=is_root,
            virtual=virtual,
            smart=smart,
        )
        device.device_class = device.infer_class()
        devices.append(device)

    if not devices:
        _LOG.info("no block devices discovered")
    return devices
