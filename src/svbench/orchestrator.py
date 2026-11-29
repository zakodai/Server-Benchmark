"""Run orchestration: discovery, safety gates, benchmarks, scoring, reports, resume."""

from __future__ import annotations

import contextlib
import re
import shutil
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from svbench import METHODOLOGY_VERSION, SCHEMA_VERSION, __version__
from svbench.baselines import load_baseline_db
from svbench.benchmarks import RunContext, run_benchmarks
from svbench.benchmarks.context import ProgressSink
from svbench.benchmarks.registry import select_benchmarks
from svbench.config import RunConfig
from svbench.discovery import discover_environment, discover_hardware
from svbench.errors import ConfigError, PreconditionError, SafetyError
from svbench.logging_utils import get_logger
from svbench.models import RunResult, to_jsonable
from svbench.models_io import benchmark_result_from_dict
from svbench.paths import ensure_dir, is_host_root, state_dir
from svbench.reporting.compare import compare_runs
from svbench.reporting.html import write_html
from svbench.reporting.redact import build_redactor, redact_run_dict
from svbench.reporting.terminal_json import write_json
from svbench.scoring import ScoreEngine
from svbench.state import StateStore
from svbench.timeutil import iso_now
from svbench.tuning import TuningSession
from svbench.utils.fs import HostFS
from svbench.utils.proc import CommandRunner

_LOG = get_logger(__name__)


@dataclass
class RunOutcome:
    run: RunResult
    json_path: Path | None = None
    html_path: Path | None = None
    exit_code: int = 0
    interrupted: bool = False
    checkpoint: Path | None = None
    report_data: dict[str, Any] = field(default_factory=dict)


def new_run_id() -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _checkpoint_path(root: Path, run_id: str) -> Path:
    return root / "checkpoints" / f"{run_id}.state.json"


def _latest_checkpoint(root: Path) -> Path | None:
    directory = root / "checkpoints"
    if not directory.is_dir():
        return None
    candidates = sorted(
        directory.glob("*.state.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    return candidates[0] if candidates else None


def _load_resume(config: RunConfig, root: Path) -> tuple[Path, dict[str, Any]] | None:
    if not config.resume:
        return None
    requested = config.resume
    if requested in {"latest", "true", "1"}:
        path = _latest_checkpoint(root)
        if path is None:
            raise PreconditionError("--resume requested but no checkpoint was found")
    else:
        candidate = Path(requested).expanduser()
        if candidate.is_file():
            path = candidate
        elif requested in {"latest"}:
            path = _latest_checkpoint(root)
        else:
            path = _checkpoint_path(root, requested)
    if path is None or not path.is_file():
        raise PreconditionError(f"checkpoint not found: {requested}")
    store = StateStore(path)
    data = store.load()
    if data is None:
        raise PreconditionError(f"checkpoint is unreadable: {path}")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise PreconditionError(
            f"checkpoint {path} uses schema {data.get('schema_version')}; expected {SCHEMA_VERSION}"
        )
    return path, data


def _options(config: RunConfig) -> dict[str, Any]:
    from typing import cast

    return cast(dict[str, Any], to_jsonable(asdict(config)))


def _preflight(config: RunConfig, hardware: Any, environment: Any, ctx: RunContext) -> None:
    if not hardware.platform_supported and not config.dry_run:
        raise PreconditionError(
            "no Linux /proc or /sys found. Run svbench on the Linux host being measured "
            "(advanced: --root points at a captured sysroot)."
        )
    cores = environment.effective_cores or hardware.cpu.logical_threads or 1
    load = hardware.os.loadavg
    if load and not config.force and not config.dry_run and load[0] > 0.5 * max(1, cores):
        raise PreconditionError(
            f"1-minute load average {load[0]:.2f} exceeds 0.5 × {cores} effective CPUs. "
            "Stop background work or use --force to measure anyway."
        )
    if config.destructive:
        if not config.confirmation or config.confirmation != "DESTROY":
            raise SafetyError("destructive mode requires --confirm DESTROY")
        if not environment.is_root:
            raise SafetyError("destructive raw-device writes require root")
        assert config.disk_device is not None
        path = Path(config.disk_device)
        if not path.exists():
            raise SafetyError(f"disk device not found: {path}")
        if not _is_block_device(path):
            raise SafetyError(f"--disk-device is not a block device: {path}")
        # Resolve /dev/disk/by-id, mapper and similar symlinks before checking
        # whether the underlying device is mounted or hosts the root filesystem.
        device_name = path.resolve().name
        device = next((d for d in hardware.storage if d.name == device_name), None)
        if device and (device.is_root_device or device.mountpoints):
            raise SafetyError(
                f"refusing destructive writes to /dev/{device_name}: it is mounted or hosts the root filesystem"
            )
    if config.only & {"storage"} and not config.dry_run:
        tool = environment.tool("fio")
        if tool is None or not tool.available:
            _LOG.warning("storage selected but fio is not installed; storage will be skipped")


def _is_block_device(path: Path) -> bool:
    try:
        import stat

        return stat.S_ISBLK(path.stat().st_mode)
    except OSError:
        return False


def run_plan(config: RunConfig, *, progress: ProgressSink | None = None) -> list[dict[str, Any]]:
    """Produce a dry-run plan without executing benchmarks or compiling helpers."""
    config.validate()
    config.dry_run = True
    progress = progress or ProgressSink()
    runner = CommandRunner(dry_run=True, allow_external=is_host_root(config.root))
    fs = HostFS(config.root)
    hardware = discover_hardware(fs, runner, include_smart=False)
    environment = discover_environment(hardware, fs, runner)
    root = Path(config.state_dir).expanduser() if config.state_dir else state_dir()
    workdir = Path(tempfile.mkdtemp(prefix="svbench-plan-", dir=str(ensure_dir(root))))
    context = RunContext(
        config=config,
        hardware=hardware,
        environment=environment,
        runner=runner,
        fs=fs,
        workdir=workdir,
        progress=progress,
        run_id="plan",
    )
    try:
        _preflight(config, hardware, environment, context)
        items: list[dict[str, Any]] = []
        for benchmark in select_benchmarks(config.only):
            available, reason = benchmark.available(context)
            entry: dict[str, Any] = {
                "benchmark": benchmark.id,
                "category": benchmark.category,
                "name": benchmark.name,
                "available": available,
                "reason": reason,
                "plans": [],
            }
            if available:
                for planned in benchmark.plan(context):
                    entry["plans"].append(planned.to_dict())
            items.append(entry)
        return items
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def execute_run(
    config: RunConfig,
    *,
    progress: ProgressSink | None = None,
    artifact_prefix: str | None = None,
) -> RunOutcome:
    config.validate()
    progress = progress or ProgressSink()
    db = load_baseline_db(config.baseline_file)
    root = Path(config.state_dir).expanduser() if config.state_dir else state_dir()
    ensure_dir(root)
    run_id = (
        re.sub(r"[^A-Za-z0-9_.-]+", "-", config.run_id or new_run_id()).strip("-") or new_run_id()
    )
    checkpoint_path: Path | None = None
    checkpoint_data: dict[str, Any] | None = None
    if config.resume:
        loaded = _load_resume(config, root)
        if loaded:
            checkpoint_path, checkpoint_data = loaded
            run_id = str(checkpoint_data.get("run_id") or run_id)
    runner = CommandRunner(allow_external=is_host_root(config.root))
    fs = HostFS(config.root)
    hardware = discover_hardware(fs, runner, include_smart=True)
    environment = discover_environment(hardware, fs, runner)
    if (
        checkpoint_data
        and checkpoint_data.get("fingerprint")
        and not config.force
        and checkpoint_data["fingerprint"] != hardware.fingerprint()
    ):
        raise PreconditionError(
            "checkpoint hardware fingerprint does not match this host; refusing to mix results "
            "(use --force only if you are certain the hardware is unchanged)"
        )
    were = checkpoint_data.get("workdir") if checkpoint_data else None
    if were and Path(str(were)).is_dir():
        workdir = Path(str(were))
    else:
        workdir = Path(
            tempfile.mkdtemp(prefix=f"svbench-{run_id}-", dir=str(ensure_dir(root / "work")))
        )
    context = RunContext(
        config=config,
        hardware=hardware,
        environment=environment,
        runner=runner,
        fs=fs,
        workdir=workdir,
        progress=progress,
        run_id=run_id,
    )
    warnings: list[str] = []
    errors: list[str] = []
    tuning = TuningSession(config, hardware)
    completed_results = []
    completed_ids: set[str] = set()
    if checkpoint_data:
        if checkpoint_data.get("profile") and checkpoint_data.get("profile") != config.profile:
            warnings.append(
                f"resumed run used profile {checkpoint_data.get('profile')!r}; current profile is {config.profile!r}"
            )
        for raw in checkpoint_data.get("results", []):
            if isinstance(raw, dict):
                try:
                    restored = benchmark_result_from_dict(raw)
                except (KeyError, TypeError, ValueError) as exc:
                    warnings.append(f"ignored malformed checkpoint result: {exc}")
                    continue
                # Only successful/partial results are final. Failed, invalid
                # and skipped benchmarks are retried on resume.
                if restored.status in {"ok", "partial"}:
                    completed_results.append(restored)
                    completed_ids.add(restored.benchmark_id)
    selected = select_benchmarks(config.only)
    pending = [b for b in selected if b.id not in completed_ids]
    progress.set_total(len(selected))
    store = StateStore(checkpoint_path or _checkpoint_path(root, run_id))
    run_started = iso_now()
    interrupted = False
    new_results: list[Any] = []

    def checkpoint() -> None:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "created_at": run_started,
            "profile": config.profile,
            "options": _options(config),
            "fingerprint": hardware.fingerprint(),
            "workdir": str(workdir),
            "completed": False,
            "results": [
                to_jsonable(asdict(result)) for result in [*completed_results, *new_results]
            ],
        }
        checkpoint_path_local = store.path
        ensure_dir(checkpoint_path_local.parent)
        store.save(payload)

    def on_result(result: Any) -> None:
        new_results.append(result)

    try:
        if not config.dry_run:
            _preflight(config, hardware, environment, context)
            if is_host_root(config.root):
                tuning.apply()
                warnings.extend(tuning.warnings)
            else:
                warnings.append(
                    "CPU governor/priority tuning is disabled because --root is not the host root"
                )
            # Record the state that was actually used for the measurements, not
            # the pre-tuning discovery snapshot.
            if tuning.applied_governor:
                hardware.cpu.governor = tuning.applied_governor
                hardware.warnings = [
                    warning for warning in hardware.warnings if "CPU governor is" not in warning
                ]
            if tuning.applied_turbo is not None:
                hardware.cpu.turbo_enabled = tuning.applied_turbo
                hardware.warnings = [
                    warning
                    for warning in hardware.warnings
                    if "turbo/boost is disabled" not in warning
                ]
            checkpoint()
            run_benchmarks(pending, context, on_result=on_result, checkpoint=checkpoint)
    except (PreconditionError, SafetyError):
        # Refuse cleanly before producing a misleading report. Tuning is
        # restored by the finally block below.
        if not config.keep_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        raise
    except KeyboardInterrupt:
        interrupted = True
        warnings.append("run interrupted by user; partial results were checkpointed")
        checkpoint()
        _LOG.warning("run interrupted; partial results saved to %s", store.path)
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
        _LOG.exception("run failed before completion")
        with contextlib.suppress(OSError):
            checkpoint()
    finally:
        tuning.restore()

    all_results = [*completed_results, *new_results]
    for benchmark_result in all_results:
        if benchmark_result.status in {"skipped", "failed", "invalid", "partial"}:
            reason = "; ".join(benchmark_result.errors or benchmark_result.warnings[:1])
            warnings.append(
                f"{benchmark_result.benchmark_id} was {benchmark_result.status}"
                + (f": {reason}" if reason else "")
            )
    run = RunResult(
        run_id=run_id,
        command="run",
        profile=config.profile,
        created_at=run_started,
        schema_version=SCHEMA_VERSION,
        tool_version=__version__,
        methodology_version=METHODOLOGY_VERSION,
        hostname=environment.selected_env.get("HOSTNAME") or hardware.os.hostname,
        hardware_id=hardware.fingerprint(),
        hardware=hardware,
        environment=environment,
        benchmarks=all_results,
        options=_options(config),
        warnings=warnings,
        errors=errors,
        completed=not interrupted and not errors,
    )
    run.warnings.extend(hardware.warnings)
    run.warnings = list(dict.fromkeys(run.warnings))
    if all_results:
        try:
            engine = ScoreEngine(db, config)
            run.score = engine.score(hardware, environment, all_results)
            if run.score and run.score.warnings:
                run.warnings.extend(run.score.warnings)
                run.warnings = list(dict.fromkeys(run.warnings))
        except Exception as exc:
            errors.append(f"scoring failed: {type(exc).__name__}: {exc}")
            run.errors = errors
            _LOG.exception("scoring failed")
    else:
        run.errors.append("no benchmarks were completed")
        run.errors = list(dict.fromkeys(run.errors))
    failed_stages = any(r.status in {"failed", "invalid"} for r in all_results)
    run.completed = not interrupted and not run.errors and not failed_stages
    run.warnings = list(dict.fromkeys(run.warnings))

    redactor = build_redactor(hardware, run.hostname) if config.redact else None
    run_data = run.to_dict()
    report_data = redact_run_dict(run_data, redactor) if redactor else run_data

    json_path: Path | None = None
    html_path: Path | None = None
    out_dir = Path(config.out_dir).expanduser()
    if config.output in {"json", "html", "both"}:
        ensure_dir(out_dir)
        prefix = artifact_prefix or f"svbench-{run_id}"
        if config.output in {"json", "both"}:
            json_path = out_dir / f"{prefix}.json"
        if config.output in {"html", "both"}:
            html_path = out_dir / f"{prefix}.html"
        run.artifacts = {
            **({"json": str(json_path)} if json_path else {}),
            **({"html": str(html_path)} if html_path else {}),
        }
        run_data = run.to_dict()
        report_data = redact_run_dict(run_data, redactor) if redactor else run_data
        if json_path:
            write_json(json_path, report_data)
        if html_path:
            write_html(html_path, report_data)
    if run.completed and not interrupted:
        try:
            store.delete()
            checkpoint_path = None
        except OSError:
            pass
    else:
        checkpoint_path = store.path
        with contextlib.suppress(OSError):
            checkpoint()
    if not config.keep_workdir and workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
    exit_code = (
        0
        if (run.completed and run.score is not None and run.score.valid and not failed_stages)
        else 1
    )
    if interrupted:
        exit_code = 130
    return RunOutcome(
        run=run,
        json_path=json_path,
        html_path=html_path,
        exit_code=exit_code,
        interrupted=interrupted,
        checkpoint=checkpoint_path,
        report_data=report_data,
    )


def compare_files(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    if (
        left.get("schema_version") != SCHEMA_VERSION
        or right.get("schema_version") != SCHEMA_VERSION
    ):
        raise ConfigError(
            "both files must be svbench result JSON documents with a supported schema"
        )
    return compare_runs(left, right)


def discover_only(config: RunConfig) -> dict[str, Any]:
    runner = CommandRunner(allow_external=is_host_root(config.root))
    fs = HostFS(config.root)
    hardware = discover_hardware(fs, runner, include_smart=True)
    environment = discover_environment(hardware, fs, runner)
    data = {
        "schema_version": SCHEMA_VERSION,
        "tool_version": __version__,
        "generated_at": iso_now(),
        "hostname": hardware.os.hostname,
        "hardware_id": hardware.fingerprint(),
        "hardware": hardware,
        "environment": environment,
        "warnings": hardware.warnings + environment.warnings,
    }
    from typing import cast

    payload = cast(dict[str, Any], to_jsonable(data))
    redactor = build_redactor(hardware, hardware.os.hostname) if config.redact else None
    return redact_run_dict(payload, redactor) if redactor else payload
