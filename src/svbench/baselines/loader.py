"""Load, merge and validate the packaged baseline database."""

from __future__ import annotations

import importlib.resources
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from svbench.baselines.schema import BaselineClass, parse_class
from svbench.errors import BaselineError
from svbench.logging_utils import get_logger

_LOG = get_logger(__name__)

SUPPORTED_SCHEMA = 1


@dataclass
class BaselineDB:
    version: str
    classes: list[BaselineClass]
    schema_version: int = SUPPORTED_SCHEMA
    category_weights: dict[str, float] = field(
        default_factory=lambda: {
            "cpu": 0.35,
            "memory": 0.20,
            "storage": 0.25,
            "network": 0.10,
            "system": 0.10,
        }
    )
    sources: list[str] = field(default_factory=list)
    provenance: str = ""

    def by_id(self, class_id: str) -> BaselineClass | None:
        return next((c for c in self.classes if c.id == class_id), None)

    def of_kind(self, kind: str) -> list[BaselineClass]:
        return [c for c in self.classes if c.kind == kind]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "baseline_version": self.version,
            "category_weights": self.category_weights,
            "sources": self.sources,
            "provenance": self.provenance,
            "classes": [c.to_dict() for c in self.classes],
        }


def _packaged_path() -> Path:
    return Path(
        str(importlib.resources.files("svbench").joinpath("baselines/data/baseline-v1.yaml"))
    )


def _read_document(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BaselineError(f"cannot read baseline file {path}: {exc}") from exc
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise BaselineError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise BaselineError(f"baseline file {path} must contain a top-level mapping")
    return document


def _parse_document(
    document: dict[str, Any], source: str
) -> tuple[str, list[BaselineClass], dict[str, float], int, str]:
    schema = document.get("schema_version", 1)
    if schema != SUPPORTED_SCHEMA:
        raise BaselineError(
            f"{source}: unsupported baseline schema_version {schema!r} (expected {SUPPORTED_SCHEMA})"
        )
    raw_classes = document.get("classes")
    if not isinstance(raw_classes, list) or not raw_classes:
        raise BaselineError(f"{source}: 'classes' must be a non-empty list")
    classes: list[BaselineClass] = []
    seen: set[str] = set()
    for raw in raw_classes:
        parsed = parse_class(raw)
        if parsed.id in seen:
            raise BaselineError(f"{source}: duplicate class id {parsed.id!r}")
        seen.add(parsed.id)
        classes.append(parsed)
    weights_raw = document.get("category_weights", {})
    if weights_raw and not isinstance(weights_raw, dict):
        raise BaselineError(f"{source}: category_weights must be a mapping")
    default_weights = {
        "cpu": 0.35,
        "memory": 0.20,
        "storage": 0.25,
        "network": 0.10,
        "system": 0.10,
    }
    weights = (
        {key: float(weights_raw.get(key, default)) for key, default in default_weights.items()}
        if weights_raw
        else default_weights
    )
    if any(value < 0 for value in weights.values()):
        raise BaselineError(f"{source}: category weights cannot be negative")
    if sum(weights.values()) <= 0:
        raise BaselineError(f"{source}: category weights sum to zero")
    version = str(document.get("baseline_version", "unversioned"))
    provenance = str(document.get("provenance", ""))
    return version, classes, weights, int(schema), provenance


def load_baseline_db(
    user_path: str | Path | None = None,
    *,
    seed_path: str | Path | None = None,
) -> BaselineDB:
    seed = Path(seed_path) if seed_path else _packaged_path()
    document = _read_document(seed)
    version, classes, weights, schema, provenance = _parse_document(document, str(seed))
    sources = [str(seed)]
    if user_path:
        user = Path(user_path).expanduser()
        if not user.is_file():
            raise BaselineError(f"baseline override file not found: {user}")
        user_doc = _read_document(user)
        user_version, user_classes, user_weights, _schema, user_prov = _parse_document(
            user_doc, str(user)
        )
        by_id = {cls.id: cls for cls in classes}
        for user_class in user_classes:
            existing = by_id.get(user_class.id)
            if existing is None:
                classes.append(user_class)
                by_id[user_class.id] = user_class
                continue
            merged_metrics = dict(existing.metrics)
            merged_metrics.update(user_class.metrics)
            existing.metrics = merged_metrics
            # User metadata wins where it adds information.
            existing.name = user_class.name or existing.name
            existing.confidence = max(existing.confidence, user_class.confidence)
            existing.provenance = user_class.provenance or existing.provenance
            if user_class.models:
                existing.models = user_class.models
        weights.update(user_weights)
        version = f"{version}+{user_version}"
        provenance = f"{provenance}; override: {user_prov}" if user_prov else provenance
        sources.append(str(user))
    total = sum(weights.values())
    if total <= 0:
        raise BaselineError("baseline category weights sum to zero")
    weights = {key: value / total for key, value in weights.items()}
    return BaselineDB(
        version=version,
        classes=classes,
        schema_version=schema,
        category_weights=weights,
        sources=sources,
        provenance=provenance,
    )


def validate_baseline_file(path: str | Path) -> tuple[list[str], dict[str, int]]:
    """Validate a file and return (errors, counts). Used by the CLI."""
    errors: list[str] = []
    counts: dict[str, int] = {}
    try:
        document = _read_document(Path(path).expanduser())
        _version, classes, _weights, _schema, _prov = _parse_document(document, str(path))
        for cls in classes:
            counts[cls.kind] = counts.get(cls.kind, 0) + 1
    except BaselineError as exc:
        errors.append(str(exc))
    return errors, counts
