"""Safe external-command execution.

No shell is ever used.  Commands are argv lists, locales are pinned for stable
parsing, stdin is closed, and every call has a timeout.  A dry-run runner does
not execute anything; benchmarks expose their planned argv through ``plan()``
instead.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from svbench.logging_utils import get_logger

_LOG = get_logger(__name__)


@dataclass
class CommandResult:
    argv: list[str]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    duration_s: float = 0.0
    timed_out: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and self.error is None

    def to_dict(self) -> dict[str, object]:
        return {
            "argv": self.argv,
            "returncode": self.returncode,
            "duration_s": self.duration_s,
            "timed_out": self.timed_out,
            "error": self.error,
            "stdout_tail": self.stdout[-2000:],
            "stderr_tail": self.stderr[-2000:],
        }


@dataclass
class CommandRunner:
    dry_run: bool = False
    allow_external: bool = True
    default_timeout: float = 120.0
    env: Mapping[str, str] | None = None
    history: list[dict[str, object]] = field(default_factory=list)

    def which(self, program: str) -> str | None:
        if not self.allow_external:
            return None
        if self.dry_run and not shutil.which(program):
            return None
        return shutil.which(program)

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float | None = None,
        check: bool = False,
        cwd: str | Path | None = None,
        input_text: str | None = None,
        env_overrides: Mapping[str, str] | None = None,
    ) -> CommandResult:
        args = [str(a) for a in argv]
        if not self.allow_external:
            return CommandResult(
                argv=args,
                returncode=127,
                error="external tools disabled while inspecting a non-host sysroot",
            )
        if self.dry_run:
            _LOG.info("dry-run command: %s", " ".join(args))
            return CommandResult(argv=args, returncode=0, stdout="", stderr="")

        environment = {
            "PATH": os.environ.get(
                "PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
            ),
            "LC_ALL": "C",
            "LANG": "C",
            "LANGUAGE": "C",
            "TZ": "UTC",
            "PYTHONHASHSEED": "0",
        }
        if self.env:
            environment.update(self.env)
        if env_overrides:
            environment.update(env_overrides)

        started = time.monotonic()
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout if timeout is not None else self.default_timeout,
                check=False,
                cwd=str(cwd) if cwd else None,
                input=input_text,
                env=environment,
                stdin=subprocess.DEVNULL if input_text is None else None,
            )
            result = CommandResult(
                argv=args,
                returncode=completed.returncode,
                stdout=completed.stdout or "",
                stderr=completed.stderr or "",
                duration_s=time.monotonic() - started,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = (
                exc.stdout.decode("utf-8", "replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            stderr = (
                exc.stderr.decode("utf-8", "replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            result = CommandResult(
                argv=args,
                returncode=None,
                stdout=stdout,
                stderr=stderr,
                duration_s=time.monotonic() - started,
                timed_out=True,
                error=f"timed out after {timeout}s",
            )
        except (OSError, ValueError) as exc:
            result = CommandResult(
                argv=args,
                returncode=None,
                duration_s=time.monotonic() - started,
                error=str(exc),
            )

        self.history.append(
            {
                "argv": args,
                "returncode": result.returncode,
                "duration_s": round(result.duration_s, 3),
                "timed_out": result.timed_out,
            }
        )
        if len(self.history) > 500:
            del self.history[:250]
        if check and not result.ok:
            raise subprocess.CalledProcessError(
                result.returncode or 1, args, output=result.stdout, stderr=result.stderr
            )
        return result


def first_line(text: str | None, *, limit: int = 200) -> str | None:
    if not text:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:limit]
    return None
