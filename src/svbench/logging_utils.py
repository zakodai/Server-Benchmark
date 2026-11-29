"""Structured logging and shared redaction helpers.

Logs go to stderr so the terminal report on stdout stays machine-parseable.
``--json-logs`` emits one JSON object per line for ingestion by log shippers.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_HOSTISH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{2,253}$")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("benchmark", "stage", "event", "duration_s", "error_code"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


class RedactingFilter(logging.Filter):
    def __init__(self, secrets: list[str] | None = None) -> None:
        super().__init__()
        self.secrets = sorted(
            {s for s in (secrets or []) if s and len(s) >= 2}, key=len, reverse=True
        )

    def redact(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        text = _MAC_RE.sub("[REDACTED-MAC]", text)
        text = _UUID_RE.sub("[REDACTED-UUID]", text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self.redact(record.msg)
        if record.args:
            record.args = tuple(self.redact(a) if isinstance(a, str) else a for a in record.args)
        return True


def setup_logging(*, json_logs: bool = False, verbose: bool = False) -> None:
    root = logging.getLogger("svbench")
    if root.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    if json_logs:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.propagate = False


def get_logger(name: str) -> logging.Logger:
    if name.startswith("svbench"):
        return logging.getLogger(name)
    return logging.getLogger(f"svbench.{name}")


def is_probably_hostname(value: str) -> bool:
    """Conservative hostname heuristic used only when applying redaction."""
    return bool(_HOSTISH_RE.match(value)) and not value.replace(".", "").isdigit()
