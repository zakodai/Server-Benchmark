"""svbench - deep, reproducible Linux server benchmarking with defensible scoring."""

from __future__ import annotations

__all__ = ["METHODOLOGY_VERSION", "SCHEMA_VERSION", "TOOL_NAME", "__version__"]

__version__ = "0.1.1"
TOOL_NAME = "svbench"
# Bump when the persisted JSON shape changes incompatibly.
SCHEMA_VERSION = 1
# Bump when measurements or score normalization change in a way that makes
# scores incomparable with earlier versions.
METHODOLOGY_VERSION = "1.1"
