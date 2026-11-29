"""Redaction of identifiers that should not leave the host in shared reports."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from svbench.models import HardwareInfo, to_jsonable

_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


@dataclass
class Redactor:
    secrets: list[str]
    redact_ips: bool = False

    def __post_init__(self) -> None:
        self.secrets = sorted(
            {s for s in self.secrets if s and len(s) >= 3 and s not in {"unknown", "None"}},
            key=len,
            reverse=True,
        )

    def text(self, value: str) -> str:
        result = value
        for secret in self.secrets:
            result = result.replace(secret, "[REDACTED]")
        result = _MAC_RE.sub("[REDACTED-MAC]", result)
        result = _UUID_RE.sub("[REDACTED-UUID]", result)
        if self.redact_ips:
            # Preserve version-like strings and loopback.
            result = _IPV4_RE.sub(
                lambda m: m.group(0)
                if m.group(0).startswith(("127.", "0.", "255."))
                else "[REDACTED-IP]",
                result,
            )
        return result

    def data(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {str(key): self.data(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.data(item) for item in value]
        if isinstance(value, tuple):
            return [self.data(item) for item in value]
        return value


def build_redactor(
    hardware: HardwareInfo, hostname: str | None = None, *, redact_ips: bool = False
) -> Redactor:
    secrets: list[str] = []
    if hostname:
        secrets.append(hostname)
    for value in (hardware.platform.serial, hardware.platform.uuid, hardware.os.hostname):
        if value:
            secrets.append(value)
    for disk in hardware.storage:
        if disk.serial:
            secrets.append(disk.serial)
    for nic in hardware.network:
        if nic.mac:
            secrets.append(nic.mac)
    return Redactor(secrets=list(dict.fromkeys(secrets)), redact_ips=redact_ips)


def redact_run_dict(data: dict[str, Any], redactor: Redactor) -> dict[str, Any]:
    from typing import cast

    return cast(dict[str, Any], to_jsonable(redactor.data(data)))


def redactor_from_data(data: dict[str, Any]) -> Redactor:
    """Best-effort redactor for an already-serialized report."""
    secrets: list[str] = []

    def walk(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                walk(child, str(child_key))
        elif isinstance(value, list):
            for child in value:
                walk(child, key)
        elif isinstance(value, str):
            lowered = key.lower()
            if any(token in lowered for token in ("serial", "mac", "hostname", "uuid")):
                secrets.append(value)

    walk(data)
    return Redactor(secrets=list(dict.fromkeys(secrets)))
