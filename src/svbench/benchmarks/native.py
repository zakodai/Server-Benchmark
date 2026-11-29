"""Compile-on-demand native memory probe.

Only a C compiler is required.  Compilation is cached by the hash of the C
source, compiler identity and platform.  If compilation fails, the benchmark
degrades to portable copy-bandwidth measurements rather than aborting.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import os
import shlex
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from svbench.benchmarks.context import RunContext
from svbench.errors import BenchmarkError
from svbench.logging_utils import get_logger
from svbench.paths import cache_dir, ensure_dir

_LOG = get_logger(__name__)


@dataclass
class NativeEngineInfo:
    path: Path | None
    compiler: str | None
    source_sha256: str | None
    error: str | None = None

    @property
    def available(self) -> bool:
        return self.path is not None


def _compiler_candidates(ctx: RunContext) -> list[list[str]]:
    candidates: list[list[str]] = []
    env_cc = os.environ.get("CC")
    if env_cc:
        candidates.append(shlex.split(env_cc))
    for name in ("cc", "gcc", "clang"):
        path = shutil.which(name) or (ctx.runner.which(name) if not ctx.config.dry_run else None)
        if path:
            candidates.append([path])
    # Deduplicate by executable name.
    unique: list[list[str]] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = Path(candidate[0]).name
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _source_text() -> tuple[bytes, str]:
    resource = importlib.resources.files("svbench").joinpath("native/engine.c")
    data = resource.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def compiler_available(ctx: RunContext) -> bool:
    return bool(_compiler_candidates(ctx))


def ensure_engine(ctx: RunContext) -> NativeEngineInfo:
    try:
        source, digest = _source_text()
    except (OSError, ModuleNotFoundError) as exc:
        return NativeEngineInfo(None, None, None, f"native source unavailable: {exc}")
    compilers = _compiler_candidates(ctx)
    if not compilers:
        return NativeEngineInfo(None, None, digest, "no C compiler (cc/gcc/clang) found")
    compiler = compilers[0]
    binary_name = "engine.exe" if os.name == "nt" else "engine"
    cache_key = hashlib.sha256(
        (digest + "|" + " ".join(compiler) + "|" + os.name).encode()
    ).hexdigest()[:16]
    target_dir = ensure_dir(cache_dir() / "native" / cache_key)
    binary = target_dir / binary_name
    if binary.is_file() and os.access(binary, os.X_OK):
        return NativeEngineInfo(binary, " ".join(compiler), digest)

    source_path = target_dir / "engine.c"
    source_path.write_bytes(source)
    descriptor, temp_name = tempfile.mkstemp(prefix=".engine-", dir=target_dir, suffix=".tmp")
    os.close(descriptor)
    temp_path = Path(temp_name)
    try:
        result = ctx.runner.run(
            [*compiler, "-O2", "-std=c11", "-o", str(temp_path), str(source_path)],
            timeout=90,
        )
        if not result.ok or not temp_path.is_file():
            error = (result.stderr or result.stdout or result.error or "compiler failed").strip()
            return NativeEngineInfo(None, " ".join(compiler), digest, error[-500:])
        if os.name != "nt":
            os.chmod(temp_path, 0o755)
        os.replace(temp_path, binary)
    except OSError as exc:
        return NativeEngineInfo(None, " ".join(compiler), digest, str(exc))
    finally:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass
    _LOG.info("compiled native memory probe with %s", " ".join(compiler))
    return NativeEngineInfo(binary, " ".join(compiler), digest)


def run_engine(
    ctx: RunContext, engine: NativeEngineInfo, mode: str, *args: str, timeout: float = 120.0
) -> dict[str, float]:
    if engine.path is None:
        raise BenchmarkError("native engine is unavailable")
    command = [str(engine.path), mode, *args]
    prefix = ctx.taskset_prefix(ctx.pick_cpu())
    result = ctx.runner.run(prefix + command, timeout=timeout)
    if not result.ok:
        raise BenchmarkError(
            f"native {mode} failed: {result.error or result.stderr.strip()[-300:] or result.returncode}"
        )
    import json

    try:
        payload = json.loads(result.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as exc:
        raise BenchmarkError(f"native {mode} returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict) or "value" not in payload:
        raise BenchmarkError(f"native {mode} response missing value")
    try:
        value = float(payload["value"])
    except (TypeError, ValueError) as exc:
        raise BenchmarkError(f"native {mode} value is not numeric") from exc
    return {str(k): v for k, v in payload.items() if isinstance(v, int | float)} | {"value": value}
