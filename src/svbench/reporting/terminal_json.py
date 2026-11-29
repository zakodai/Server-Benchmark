"""JSON report I/O utilities."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from svbench.reporting.redact import Redactor, redact_run_dict
from svbench.state import atomic_write_text


def write_json(path: Path, data: dict[str, Any], *, redactor: Redactor | None = None) -> Path:
    payload = redact_run_dict(data, redactor) if redactor else data
    atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False))
    return path


def load_json(path: str | Path) -> dict[str, Any]:
    target = Path(path).expanduser()
    text = target.read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"{target} does not contain a JSON object")
    if "schema_version" not in data:
        raise ValueError(f"{target} is not an svbench result (missing schema_version)")
    return data
