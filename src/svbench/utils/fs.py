"""Read-only filesystem probe with an injectable root.

Every discovery module accepts a :class:`HostFS`.  Production uses ``root="/"``;
tests point it at a fixture tree.  Paths are expressed as POSIX-style absolute
paths (``/proc/cpuinfo``) so discovery code never concatenates host paths.
"""

from __future__ import annotations

import errno
from collections.abc import Iterable
from pathlib import Path


class HostFS:
    def __init__(self, root: str | Path = "/", *, collect_errors: bool = True) -> None:
        self.root = Path(root)
        self.collect_errors = collect_errors
        self.errors: list[str] = []

    def _resolve(self, virtual_path: str) -> Path:
        clean = virtual_path.replace("\\", "/")
        if clean.startswith("/"):
            clean = clean[1:]
        if ".." in Path(clean).parts:
            raise ValueError(f"path traversal rejected: {virtual_path!r}")
        return self.root / clean if clean else self.root

    def _record(self, virtual_path: str, exc: BaseException) -> None:
        if isinstance(exc, FileNotFoundError):
            return
        if isinstance(exc, PermissionError):
            message = f"permission denied: {virtual_path}"
        elif isinstance(exc, OSError) and exc.errno == errno.ENODATA:
            return
        else:
            message = f"{virtual_path}: {exc}"
        if self.collect_errors and message not in self.errors:
            self.errors.append(message)

    def virtual(self, path: Path) -> str:
        try:
            rel = path.relative_to(self.root)
        except ValueError:
            return str(path)
        text = "/" + rel.as_posix().lstrip("/")
        return text

    def path(self, virtual_path: str) -> Path:
        return self._resolve(virtual_path)

    def exists(self, virtual_path: str) -> bool:
        try:
            return self._resolve(virtual_path).exists()
        except (OSError, ValueError):
            return False

    def is_dir(self, virtual_path: str) -> bool:
        try:
            return self._resolve(virtual_path).is_dir()
        except (OSError, ValueError):
            return False

    def read_text(self, virtual_path: str, default: str | None = None) -> str | None:
        try:
            return self._resolve(virtual_path).read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError) as exc:
            self._record(virtual_path, exc)
            return default

    def read_bytes(self, virtual_path: str, default: bytes | None = None) -> bytes | None:
        try:
            return self._resolve(virtual_path).read_bytes()
        except (OSError, ValueError) as exc:
            self._record(virtual_path, exc)
            return default

    def read_int(self, virtual_path: str, default: int | None = None) -> int | None:
        text = self.read_text(virtual_path)
        if text is None:
            return default
        try:
            return int(text.strip(), 0)
        except ValueError:
            return default

    def read_float(self, virtual_path: str, default: float | None = None) -> float | None:
        text = self.read_text(virtual_path)
        if text is None:
            return default
        try:
            return float(text.strip())
        except ValueError:
            return default

    def read_lines(self, virtual_path: str) -> list[str]:
        text = self.read_text(virtual_path)
        return [] if text is None else text.splitlines()

    def listdir(self, virtual_path: str) -> list[str]:
        try:
            return sorted(p.name for p in self._resolve(virtual_path).iterdir())
        except (OSError, ValueError) as exc:
            self._record(virtual_path, exc)
            return []

    def glob(self, pattern: str) -> list[str]:
        """Glob relative to the probe root, returning virtual absolute paths."""
        clean = pattern.replace("\\", "/").lstrip("/")
        try:
            results = [self.virtual(p) for p in self.root.glob(clean)]
        except (OSError, ValueError) as exc:
            self._record(pattern, exc)
            return []
        return sorted(results)

    def readlink(self, virtual_path: str) -> str | None:
        try:
            return self._resolve(virtual_path).readlink().as_posix()
        except (OSError, ValueError) as exc:
            self._record(virtual_path, exc)
            return None

    def realpath(self, virtual_path: str) -> str | None:
        """Resolve symlinks and return a path relative to the probe root."""
        try:
            target = self._resolve(virtual_path).resolve()
        except (OSError, ValueError) as exc:
            self._record(virtual_path, exc)
            return None
        try:
            return "/" + target.relative_to(self.root.resolve()).as_posix().lstrip("/")
        except ValueError:
            return target.as_posix()

    def read_many(self, paths: Iterable[str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for path in paths:
            text = self.read_text(path)
            if text is not None:
                result[path] = text
        return result
