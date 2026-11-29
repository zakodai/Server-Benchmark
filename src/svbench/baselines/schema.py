"""Baseline data model and validation.

The baseline database deliberately stays declarative YAML.  Every metric stores
its expected median, p5-p95 performance band, direction, unit and methodology
note.  No score exists without such an entry.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from svbench.errors import BaselineError
from svbench.models import Direction


def normalize_model_name(value: str) -> str:
    """Canonicalize CPU model names for resilient matching."""
    import re

    text = value.lower()
    text = re.sub(r"@\s*[0-9.]+\s*(?:ghz|mhz)", " ", text)
    text = re.sub(r"\b\d+-core\b", " ", text)
    for token in (
        "(r)",
        "(tm)",
        "cpu",
        "processor",
        "96-core",
        "64-core",
        "32-core",
        "128-core",
        "80-core",
        "48-core",
        "24-core",
        "16-core",
        "with",
        "genuine intel",
        "authenticamd",
        "amd",
        "intel",
        "ampere",
    ):
        text = text.replace(token, " ")
    text = " ".join(text.replace("@", " ").split())
    return text.strip()


@dataclass(frozen=True)
class BaselineMetric:
    key: str
    expected: float
    p5: float
    p95: float
    direction: Direction
    unit: str
    method: str = ""
    note: str = ""
    workers: int | None = None
    per_worker: bool = False
    streams: int | None = None
    floor: float | None = None
    weight: float | None = None

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.expected)
            or not math.isfinite(self.p5)
            or not math.isfinite(self.p95)
        ):
            raise BaselineError(f"{self.key}: expected/p5/p95 must be finite")
        if self.direction not in {"higher", "lower"}:
            raise BaselineError(f"{self.key}: direction must be higher or lower")
        if self.expected < 0 or self.p5 < 0 or self.p95 < 0:
            raise BaselineError(f"{self.key}: baseline values cannot be negative")
        if self.p5 > self.expected or self.expected > self.p95:
            raise BaselineError(
                f"{self.key}: require p5 <= expected <= p95 (got {self.p5:g}, {self.expected:g}, {self.p95:g})"
            )
        if self.expected == 0 and self.direction == "higher":
            raise BaselineError(
                f"{self.key}: expected zero is only valid for lower-is-better metrics"
            )
        if self.workers is not None and self.workers < 1:
            raise BaselineError(f"{self.key}: workers must be >= 1")
        if self.floor is not None and self.floor < 0:
            raise BaselineError(f"{self.key}: floor cannot be negative")
        if self.weight is not None and self.weight < 0:
            raise BaselineError(f"{self.key}: weight cannot be negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "expected": self.expected,
            "p5": self.p5,
            "p95": self.p95,
            "direction": self.direction,
            "unit": self.unit,
            "method": self.method,
            "note": self.note,
            "workers": self.workers,
            "per_worker": self.per_worker,
            "streams": self.streams,
            "floor": self.floor,
            "weight": self.weight,
        }


@dataclass
class BaselineClass:
    id: str
    kind: str
    name: str
    metrics: dict[str, BaselineMetric]
    confidence: float = 0.75
    provenance: str = ""
    vendor: str | None = None
    models: list[str] = field(default_factory=list)
    microarchitecture: str | None = None
    microarchitecture_family: str | None = None
    sockets: int | None = None
    cores_per_socket: int | None = None
    cores_total: int | None = None
    memory_type: str | None = None
    memory_speed_mts: int | None = None
    match: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise BaselineError("baseline class has an empty id")
        if self.kind not in {"cpu", "storage", "network", "system"}:
            raise BaselineError(f"{self.id}: unknown baseline kind {self.kind!r}")
        if not 0.0 <= self.confidence <= 1.0:
            raise BaselineError(f"{self.id}: confidence must be in [0, 1]")
        if (
            self.kind == "cpu"
            and not self.models
            and not self.microarchitecture
            and not self.microarchitecture_family
        ):
            raise BaselineError(f"{self.id}: CPU class needs models or a microarchitecture family")

    @property
    def label(self) -> str:
        if self.kind == "cpu":
            sockets = f"{self.sockets}S" if self.sockets else "?"
            mem = (
                f"{self.memory_type}-{self.memory_speed_mts}"
                if self.memory_type and self.memory_speed_mts
                else "memory unknown"
            )
            return f"{self.name} / {sockets} / {mem}"
        return self.name

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "vendor": self.vendor,
            "models": self.models,
            "microarchitecture": self.microarchitecture,
            "microarchitecture_family": self.microarchitecture_family,
            "sockets": self.sockets,
            "cores_per_socket": self.cores_per_socket,
            "cores_total": self.cores_total,
            "memory_type": self.memory_type,
            "memory_speed_mts": self.memory_speed_mts,
            "confidence": self.confidence,
            "provenance": self.provenance,
            "match": self.match,
            "label": self.label,
            "metrics": {key: metric.to_dict() for key, metric in self.metrics.items()},
        }


def parse_metric(key: str, raw: Any, class_id: str) -> BaselineMetric:
    if not isinstance(raw, dict):
        raise BaselineError(f"{class_id}/{key}: metric must be a mapping")
    try:
        expected = float(raw["expected"])
        p5 = float(raw.get("p5", expected))
        p95 = float(raw.get("p95", expected))
    except (KeyError, TypeError, ValueError) as exc:
        raise BaselineError(f"{class_id}/{key}: expected/p5/p95 must be numeric") from exc
    direction = str(raw.get("direction", "higher"))
    unit = str(raw.get("unit", ""))
    if not unit:
        raise BaselineError(f"{class_id}/{key}: unit is required")
    return BaselineMetric(
        key=key,
        expected=expected,
        p5=p5,
        p95=p95,
        direction=direction,  # type: ignore[arg-type]
        unit=unit,
        method=str(raw.get("method", "")),
        note=str(raw.get("note", "")),
        workers=int(raw["workers"]) if raw.get("workers") is not None else None,
        per_worker=bool(raw.get("per_worker", False)),
        streams=int(raw["streams"]) if raw.get("streams") is not None else None,
        floor=float(raw["floor"]) if raw.get("floor") is not None else None,
        weight=float(raw["weight"]) if raw.get("weight") is not None else None,
    )


def parse_class(raw: Any) -> BaselineClass:
    if not isinstance(raw, dict):
        raise BaselineError("each baseline class must be a mapping")
    class_id = str(raw.get("id", "")).strip()
    if not class_id:
        raise BaselineError("baseline class is missing id")
    metrics_raw = raw.get("metrics", {})
    if not isinstance(metrics_raw, dict) or not metrics_raw:
        raise BaselineError(f"{class_id}: metrics mapping is required")
    metrics = {
        str(key): parse_metric(str(key), value, class_id) for key, value in metrics_raw.items()
    }
    return BaselineClass(
        id=class_id,
        kind=str(raw.get("kind", "")).strip(),
        name=str(raw.get("name", class_id)),
        metrics=metrics,
        confidence=float(raw.get("confidence", 0.75)),
        provenance=str(raw.get("provenance", "")),
        vendor=raw.get("vendor"),
        models=[str(m) for m in raw.get("models", [])]
        if isinstance(raw.get("models"), list)
        else [],
        microarchitecture=raw.get("microarchitecture"),
        microarchitecture_family=raw.get("microarchitecture_family"),
        sockets=int(raw["sockets"]) if raw.get("sockets") is not None else None,
        cores_per_socket=int(raw["cores_per_socket"])
        if raw.get("cores_per_socket") is not None
        else None,
        cores_total=int(raw["cores_total"]) if raw.get("cores_total") is not None else None,
        memory_type=raw.get("memory_type"),
        memory_speed_mts=int(raw["memory_speed_mts"])
        if raw.get("memory_speed_mts") is not None
        else None,
        match=raw.get("match", {}) if isinstance(raw.get("match"), dict) else {},
    )
