"""svbench command-line interface."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from svbench import __version__
from svbench.baselines import load_baseline_db, validate_baseline_file
from svbench.baselines.loader import _packaged_path
from svbench.config import RunConfig
from svbench.discovery.tables import baseline_microarchitecture_family
from svbench.errors import SVBenchError
from svbench.logging_utils import get_logger, setup_logging
from svbench.models import CATEGORIES, Category, to_jsonable
from svbench.orchestrator import compare_files, discover_only, execute_run, run_plan
from svbench.paths import user_baseline_path
from svbench.reporting.html import write_html
from svbench.reporting.progress import ProgressReporter
from svbench.reporting.redact import redact_run_dict, redactor_from_data
from svbench.reporting.terminal import render_compare, render_discovery, render_terminal
from svbench.reporting.terminal_json import load_json, write_json
from svbench.state import atomic_write_text
from svbench.utils.stats import percentile

_LOG = get_logger(__name__)

_CATEGORY_ALIASES = {
    "cpu": "cpu",
    "mem": "memory",
    "memory": "memory",
    "disk": "storage",
    "storage": "storage",
    "io": "storage",
    "net": "network",
    "network": "network",
    "sys": "system",
    "system": "system",
    "all": "all",
}


def _common_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--root", default="/", help="analysis root (default /; used for captured sysroots/testing)"
    )
    parser.add_argument(
        "--json-logs", action="store_true", help="emit structured JSON logs to stderr"
    )
    parser.add_argument("--verbose", action="store_true", help="verbose logging")
    parser.add_argument(
        "--quiet", action="store_true", help="suppress progress and terminal report"
    )
    parser.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    return parser


def build_parser() -> argparse.ArgumentParser:
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="svbench",
        description="Deep, reproducible Linux server benchmarks with baseline-relative scoring.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"svbench {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    discover = sub.add_parser(
        "discover", help="inspect hardware and environment (read-only)", parents=[common]
    )
    discover.add_argument("--json", action="store_true", help="print the full JSON inventory")
    discover.add_argument("--out", help="write the inventory to a file")
    discover.add_argument("--redact", action="store_true", help="redact serials, MACs and hostname")

    run = sub.add_parser("run", help="run benchmarks and score the host", parents=[common])
    run.add_argument("--profile", choices=["quick", "standard", "deep"], default="standard")
    run.add_argument("--only", help="comma-separated categories: cpu,memory,storage,network,system")
    run.add_argument("--duration", type=float, help="target seconds per measurement stage")
    run.add_argument("--runs", type=int, help="measured runs per workload (default from profile)")
    run.add_argument("--output", choices=["json", "html", "both", "none"], default="both")
    run.add_argument("--out-dir", default="svbench-results")
    run.add_argument("--baseline-file", help="additional/override baseline YAML or JSON")
    run.add_argument("--baseline-min-confidence", type=float, default=0.35)
    run.add_argument(
        "--destructive", action="store_true", help="allow writes to an unmounted raw block device"
    )
    run.add_argument(
        "--confirm", help="explicit confirmation token; must be DESTROY with --destructive"
    )
    run.add_argument("--force", action="store_true", help="bypass load and resume hardware checks")
    run.add_argument(
        "--resume", nargs="?", const="latest", help="resume a checkpoint (id, path, or latest)"
    )
    run.add_argument(
        "--dry-run", action="store_true", help="print planned commands without executing"
    )
    run.add_argument(
        "--allow-write", action="store_true", help="enable safe temporary-file write tests"
    )
    run.add_argument("--disk-dir", help="directory for the temporary write-test file")
    run.add_argument("--disk-device", help="raw block device for read-only (or destructive) tests")
    run.add_argument("--disk-test-file", help="existing file for read-only storage tests")
    run.add_argument(
        "--iperf-server", help="explicit iperf3 server host (svbench never scans hosts)"
    )
    run.add_argument("--iperf-port", type=int, default=5201)
    run.add_argument("--iperf-streams", type=int)
    run.add_argument(
        "--iperf-udp",
        action="store_true",
        help="run a UDP loss/jitter probe when link speed is known",
    )
    run.add_argument("--iperf-bidir", action="store_true")
    run.add_argument("--network-scope", choices=["lan", "wan"], default="lan")
    run.add_argument("--redact", action="store_true", help="redact identifiers in reports")
    run.add_argument("--no-tune", action="store_true", help="do not change the CPU governor")
    run.add_argument("--turbo", choices=["keep", "on", "off"], default="keep")
    run.add_argument("--no-pin", action="store_true", help="do not pin benchmark processes")
    run.add_argument(
        "--realtime",
        action="store_true",
        help="best-effort SCHED_FIFO priority (root; restored after)",
    )
    run.add_argument(
        "--drop-caches", action="store_true", help="drop page caches before storage tests (root)"
    )
    run.add_argument("--state-dir", help="checkpoint/state directory")
    run.add_argument("--run-id", help="explicit run id")
    run.add_argument("--keep-workdir", action="store_true")
    run.add_argument("--seed", type=int, default=0x5B3E, help="deterministic bootstrap seed")

    compare = sub.add_parser("compare", help="compare two result JSON files", parents=[common])
    compare.add_argument("left")
    compare.add_argument("right")
    compare.add_argument("--json-out", help="write the machine-readable comparison here")
    compare.add_argument("--redact", action="store_true", help="redact identifiers before display")

    report = sub.add_parser("report", help="render a saved result", parents=[common])
    report.add_argument("--input", required=True)
    report.add_argument("--format", choices=["terminal", "json", "html"], default="terminal")
    report.add_argument("--out", help="output file (HTML/JSON)")
    report.add_argument("--redact", action="store_true")

    baseline = sub.add_parser(
        "baseline", help="inspect, validate or add baselines", parents=[common]
    )
    baseline_sub = baseline.add_subparsers(dest="baseline_command", required=True)
    listing = baseline_sub.add_parser("list", parents=[common])
    listing.add_argument("--file", help="additional/override baseline file")
    listing.add_argument("--kind", choices=["cpu", "storage", "network", "system"])
    listing.add_argument("--json", action="store_true")
    validate = baseline_sub.add_parser("validate", parents=[common])
    validate.add_argument("file", nargs="?", help="file to validate (default: packaged seed)")
    add = baseline_sub.add_parser("add", parents=[common])
    add.add_argument(
        "--from", dest="source", required=True, help="result JSON to derive the baseline from"
    )
    add.add_argument("--class-id", required=True)
    add.add_argument("--name")
    add.add_argument("--kind", choices=["cpu", "storage", "network"], required=True)
    add.add_argument(
        "--file", default=str(user_baseline_path()), help="user baseline file to update"
    )
    add.add_argument("--force", action="store_true", help="replace an existing class id")
    return parser


def _only(value: str | None) -> set[Category]:
    if not value:
        return set(CATEGORIES)
    selected: set[Category] = set()
    for token in value.split(","):
        token = token.strip().lower()
        if not token:
            continue
        mapped = _CATEGORY_ALIASES.get(token)
        if mapped == "all":
            return set(CATEGORIES)
        if mapped is None:
            raise SVBenchError(
                f"unknown category {token!r}; choose cpu,memory,storage,network,system"
            )
        selected.add(mapped)  # type: ignore[arg-type]
    if not selected:
        raise SVBenchError("--only must select at least one category")
    return selected


def _run_config(args: argparse.Namespace) -> RunConfig:
    return RunConfig(
        profile=args.profile,
        only=_only(args.only),
        duration_s=args.duration,
        runs=args.runs,
        output=args.output,
        out_dir=args.out_dir,
        baseline_file=args.baseline_file,
        baseline_min_confidence=args.baseline_min_confidence,
        destructive=args.destructive,
        confirmation=args.confirm,
        force=args.force,
        resume=args.resume,
        dry_run=args.dry_run,
        allow_write=args.allow_write,
        disk_dir=args.disk_dir,
        disk_device=args.disk_device,
        disk_test_file=args.disk_test_file,
        iperf_server=args.iperf_server,
        iperf_port=args.iperf_port,
        iperf_streams=args.iperf_streams,
        iperf_udp=args.iperf_udp,
        iperf_bidir=args.iperf_bidir,
        network_scope=args.network_scope,
        redact=args.redact,
        json_logs=args.json_logs,
        tune=not args.no_tune,
        turbo=args.turbo,
        pin=not args.no_pin,
        realtime=args.realtime,
        drop_caches=args.drop_caches,
        state_dir=args.state_dir,
        run_id=args.run_id,
        quiet=args.quiet,
        verbose=args.verbose,
        root=args.root,
        seed=args.seed,
        keep_workdir=args.keep_workdir,
    )


def _print_plan(plan: list[dict[str, Any]]) -> None:
    print("svbench dry run — no benchmark commands executed")
    print("=" * 72)
    for index, item in enumerate(plan, 1):
        status = "available" if item.get("available") else f"skipped: {item.get('reason')}"
        print(f"\n[{index}] {item.get('benchmark')} ({item.get('category')}) — {status}")
        print(f"    {item.get('name')}")
        for planned in item.get("plans", []):
            print(f"    • {planned.get('description')}")
            argv = planned.get("argv") or []
            if argv:
                print("      $ " + " ".join(str(arg) for arg in argv))
            for note in planned.get("notes", []):
                print(f"      - {note}")


def cmd_discover(args: argparse.Namespace) -> int:
    config = RunConfig(root=args.root, redact=args.redact, quiet=args.quiet)
    data = discover_only(config)
    if args.json:
        text = json.dumps(to_jsonable(data), indent=2, ensure_ascii=False)
    else:
        text = render_discovery(data, color=not args.no_color)
    if args.out:
        atomic_write_text(Path(args.out).expanduser(), text + "\n")
        if not args.quiet:
            print(f"wrote {args.out}")
    else:
        print(text)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    config = _run_config(args)
    config.validate()
    if config.dry_run:
        _print_plan(run_plan(config))
        return 0
    import signal

    previous_term = None
    if hasattr(signal, "SIGTERM"):

        def _terminate(_signum: int, _frame: object) -> None:
            raise KeyboardInterrupt

        try:
            previous_term = signal.signal(signal.SIGTERM, _terminate)
        except (ValueError, OSError):
            previous_term = None
    try:
        with ProgressReporter(quiet=config.quiet) as progress:
            from svbench.benchmarks.context import ProgressSink

            outcome = execute_run(
                config,
                progress=ProgressSink(
                    callback=progress.callback,
                    on_total=progress.set_total,
                ),
            )
    finally:
        if previous_term is not None:
            with __import__("contextlib").suppress(ValueError, OSError):
                signal.signal(signal.SIGTERM, previous_term)
    if not config.quiet:
        print(render_terminal(outcome.report_data, color=not args.no_color))
    else:
        if outcome.json_path:
            print(str(outcome.json_path))
        if outcome.html_path:
            print(str(outcome.html_path))
    if outcome.interrupted:
        print("run interrupted; use --resume to continue from the checkpoint", file=sys.stderr)
        if outcome.checkpoint:
            print(f"checkpoint: {outcome.checkpoint}", file=sys.stderr)
    return outcome.exit_code


def cmd_compare(args: argparse.Namespace) -> int:
    try:
        left = load_json(args.left)
        right = load_json(args.right)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SVBenchError(f"cannot load input: {exc}") from exc
    if args.redact:
        left = redact_run_dict(left, redactor_from_data(left))
        right = redact_run_dict(right, redactor_from_data(right))
    diff = compare_files(left, right)
    print(render_compare(left, right, diff, color=not args.no_color))
    if args.json_out:
        write_json(Path(args.json_out).expanduser(), diff)
        if not args.quiet:
            print(f"\nwrote {args.json_out}", file=sys.stderr)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    try:
        data = load_json(args.input)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SVBenchError(f"cannot load {args.input}: {exc}") from exc
    redactor = redactor_from_data(data) if args.redact else None
    display = redact_run_dict(data, redactor) if redactor else data
    if args.format == "terminal":
        print(render_terminal(display, color=not args.no_color))
        return 0
    if args.format == "html":
        out = (
            Path(args.out).expanduser()
            if args.out
            else Path(args.input).expanduser().with_suffix(".html")
        )
        write_html(out, display)
        print(str(out))
        return 0
    out_text = json.dumps(display, indent=2, ensure_ascii=False)
    if args.out:
        atomic_write_text(Path(args.out).expanduser(), out_text + "\n")
        print(args.out)
    else:
        print(out_text)
    return 0


def cmd_baseline(args: argparse.Namespace) -> int:
    if args.baseline_command == "list":
        db = load_baseline_db(args.file)
        if args.json:
            print(json.dumps(db.to_dict(), indent=2, ensure_ascii=False))
            return 0
        print(f"baseline version {db.version} · schema {db.schema_version}")
        print(f"sources: {', '.join(db.sources)}")
        print(
            "category weights: " + ", ".join(f"{k}={v:.2f}" for k, v in db.category_weights.items())
        )
        print()
        print(f"  {'id':<42} {'kind':<8} {'confidence':>10} {'metrics':>8}  name")
        for cls in sorted(db.classes, key=lambda c: (c.kind, c.id)):
            if args.kind and cls.kind != args.kind:
                continue
            print(
                f"  {cls.id:<42} {cls.kind:<8} {cls.confidence:>10.2f} {len(cls.metrics):>8}  {cls.name}"
            )
        return 0
    if args.baseline_command == "validate":
        target = Path(args.file).expanduser() if args.file else _packaged_path()
        errors, counts = validate_baseline_file(target)
        if errors:
            print(f"INVALID: {target}", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            return 1
        summary = ", ".join(f"{kind}: {count}" for kind, count in sorted(counts.items()))
        print(f"OK: {target} ({summary})")
        return 0
    if args.baseline_command == "add":
        return _baseline_add(args)
    raise SVBenchError("unknown baseline command")


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:60] or "class"


def _metric_entry(
    score_metric: dict[str, Any], raw_metric: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    if score_metric.get("source") == "efficiency-rubric":
        return None
    raw_metric = raw_metric or {}
    samples = [float(v) for v in raw_metric.get("samples", []) if isinstance(v, int | float)]
    value = float(raw_metric.get("value") or score_metric.get("measured") or 0)
    if value <= 0:
        return None
    if len(samples) >= 5:
        p5 = percentile(samples, 5)
        p95 = percentile(samples, 95)
    else:
        p5, p95 = value * 0.8, value * 1.2
    p5 = max(0.0, min(p5, value))
    p95 = max(p95, value)
    return {
        "expected": round(value, 6),
        "p5": round(p5, 6),
        "p95": round(p95, 6),
        "direction": score_metric.get("direction", raw_metric.get("direction", "higher")),
        "unit": score_metric.get("unit", raw_metric.get("unit", "")),
        "method": str(
            raw_metric.get("description") or score_metric.get("name") or score_metric.get("key")
        )[:300],
        "note": "Derived from a single host run; provisional until calibrated across a fleet.",
    }


def _baseline_add(args: argparse.Namespace) -> int:
    source = Path(args.source).expanduser()
    try:
        data = load_json(source)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SVBenchError(f"cannot load run {source}: {exc}") from exc
    score = data.get("score") or {}
    metrics = score.get("metric_scores") or []
    if not metrics:
        raise SVBenchError("run has no scored metrics; cannot derive a baseline")
    prefix_map = {"cpu": ("cpu.", "mem."), "storage": ("disk.",), "network": ("net.",)}
    prefixes = prefix_map[args.kind]
    selected = [m for m in metrics if str(m.get("key", "")).startswith(prefixes)]
    if not selected:
        raise SVBenchError(f"run has no {args.kind} metrics to baseline")
    raw_metrics = {
        str(metric.get("key")): metric
        for benchmark in data.get("benchmarks", []) or []
        for metric in benchmark.get("metrics", []) or []
    }
    metrics_out = {
        str(metric["key"]): entry
        for metric in selected
        if (entry := _metric_entry(metric, raw_metrics.get(str(metric.get("key"))))) is not None
    }
    if not metrics_out:
        raise SVBenchError("selected metrics have no positive measured values to baseline")
    hardware = data.get("hardware") or {}
    cpu = hardware.get("cpu") or {}
    fields: dict[str, Any] = {
        "id": args.class_id,
        "kind": args.kind,
        "name": args.name or (cpu.get("model") if args.kind == "cpu" else args.class_id),
        "confidence": 0.55,
        "provenance": (
            f"Derived from single run {data.get('run_id')} on {data.get('created_at')}; "
            "this is a provisional local baseline, not a fleet population. See docs/BASELINES.md."
        ),
        "metrics": metrics_out,
    }
    if args.kind == "cpu":
        fields.update(
            {
                "vendor": (cpu.get("vendor") or "").split()[0].lower()
                if cpu.get("vendor")
                else None,
                "models": [cpu.get("model")] if cpu.get("model") else [],
                "microarchitecture": cpu.get("microarchitecture"),
                "microarchitecture_family": baseline_microarchitecture_family(
                    cpu.get("microarchitecture") or ""
                ),
                "sockets": cpu.get("sockets"),
                "cores_per_socket": cpu.get("cores_per_socket"),
                "cores_total": cpu.get("physical_cores"),
                "memory_type": (hardware.get("memory") or {}).get("memory_type"),
                "memory_speed_mts": (hardware.get("memory") or {}).get("speed_mts"),
                "match": {"environment": "bare-metal"},
            }
        )
    elif args.kind == "storage":
        device_class = None
        for benchmark in data.get("benchmarks", []) or []:
            if benchmark.get("category") == "storage":
                device_class = (benchmark.get("metadata") or {}).get("device_class")
                break
        if not device_class:
            raise SVBenchError("run has no storage device_class metadata")
        fields["match"] = {"device_class": device_class}
    else:
        speed = None
        for benchmark in data.get("benchmarks", []) or []:
            if benchmark.get("category") == "network":
                speed = (benchmark.get("metadata") or {}).get("link_class")
                break
        if not speed:
            raise SVBenchError("run has no network link class metadata")
        fields["match"] = {"link_class": speed, "scope": "lan"}
    target = Path(args.file).expanduser()
    document: dict[str, Any]
    if target.is_file():
        try:
            document = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise SVBenchError(f"cannot parse {target}: {exc}") from exc
        if not isinstance(document, dict):
            raise SVBenchError(f"{target} must contain a YAML mapping")
    else:
        document = {
            "schema_version": 1,
            "baseline_version": f"local-{data.get('run_id')}",
            "provenance": "Local provisional baselines derived with svbench baseline add.",
            "classes": [],
        }
    classes = document.setdefault("classes", [])
    if not isinstance(classes, list):
        raise SVBenchError(f"{target}: classes must be a list")
    existing = next(
        (c for c in classes if isinstance(c, dict) and c.get("id") == args.class_id), None
    )
    if existing and not args.force:
        raise SVBenchError(
            f"class {args.class_id!r} already exists in {target}; use --force to replace it"
        )
    if existing:
        classes[classes.index(existing)] = to_jsonable(fields)
    else:
        classes.append(to_jsonable(fields))
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, yaml.safe_dump(document, sort_keys=False, width=120))
    print(f"added provisional class {args.class_id} to {target} ({len(metrics_out)} metrics)")
    print("Use it with: svbench run --baseline-file " + str(target))
    return 0


def _configure_output_encoding() -> None:
    from typing import Any, cast

    for stream in (sys.stdout, sys.stderr):
        try:
            cast(Any, stream).reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: Iterable[str] | None = None) -> int:
    _configure_output_encoding()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    setup_logging(
        json_logs=getattr(args, "json_logs", False), verbose=getattr(args, "verbose", False)
    )
    if getattr(args, "quiet", False):
        get_logger("svbench").setLevel(50)
    try:
        if args.command == "discover":
            return cmd_discover(args)
        if args.command == "run":
            return cmd_run(args)
        if args.command == "compare":
            return cmd_compare(args)
        if args.command == "report":
            return cmd_report(args)
        if args.command == "baseline":
            return cmd_baseline(args)
        raise SVBenchError(f"unknown command {args.command}")
    except SVBenchError as exc:
        print(f"svbench: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("svbench: interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        _LOG.exception("unexpected failure")
        print(f"svbench: unexpected failure: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
