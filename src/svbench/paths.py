"""Platform directories for state, configuration and caches."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _home() -> Path:
    return Path.home()


def state_dir() -> Path:
    if env := os.environ.get("SVBENCH_STATE_DIR"):
        return Path(env).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", _home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", _home() / ".local" / "state"))
    return base / "svbench"


def cache_dir() -> Path:
    if env := os.environ.get("SVBENCH_CACHE_DIR"):
        return Path(env).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", _home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", _home() / ".cache"))
    return base / "svbench"


def config_dir() -> Path:
    if env := os.environ.get("SVBENCH_CONFIG_DIR"):
        return Path(env).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", _home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", _home() / ".config"))
    return base / "svbench"


def user_baseline_path() -> Path:
    return config_dir() / "baselines.yaml"


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def is_host_root(root: str | Path) -> bool:
    """True when a probe root refers to the actual host filesystem root."""
    try:
        candidate = Path(root).expanduser().resolve()
        host_root = Path(os.sep).resolve()
    except OSError:
        return False
    return candidate == host_root
