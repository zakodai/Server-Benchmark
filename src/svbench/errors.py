"""Typed exceptions used across svbench.

The CLI translates these into concise user-facing messages and exit codes.  A
benchmark failure never terminates the whole run; the runner records it on the
individual :class:`svbench.models.BenchmarkResult` instead.
"""

from __future__ import annotations


class SVBenchError(Exception):
    """Base class for expected, user-facing failures."""

    exit_code = 1


class ConfigError(SVBenchError):
    """Invalid command-line or configuration input."""

    exit_code = 2


class PreconditionError(SVBenchError):
    """The host is not in a state where a trustworthy run can start."""

    exit_code = 3


class SafetyError(SVBenchError):
    """A requested action was refused by a safety guard."""

    exit_code = 4


class BaselineError(SVBenchError):
    """A baseline file is missing, malformed, or incompatible."""

    exit_code = 5


class DiscoveryError(SVBenchError):
    """Hardware discovery failed in a way that prevents a meaningful run."""


class DependencyError(SVBenchError):
    """A required external tool is missing or unusable."""


class BenchmarkError(SVBenchError):
    """A benchmark failed internally."""
