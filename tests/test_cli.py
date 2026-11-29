from __future__ import annotations

import json
from pathlib import Path

from helpers import EPYC
from svbench.cli import main
from test_reporting import sample_run


def test_cli_discover_json(capsys) -> None:
    code = main(["discover", "--root", str(EPYC), "--json", "--quiet", "--no-color"])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert "EPYC 9654" in payload["hardware"]["cpu"]["model"]
    assert payload["hardware_id"]


def test_cli_dry_run(capsys) -> None:
    code = main(
        [
            "run",
            "--root",
            str(EPYC),
            "--only",
            "cpu",
            "--dry-run",
            "--quiet",
            "--no-color",
            "--no-tune",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "dry run" in captured.out.lower()
    assert "cpu.builtin" in captured.out
    assert "fio" not in captured.out.lower() or "skipped" in captured.out.lower()


def test_cli_baseline_validate_and_list(capsys) -> None:
    assert main(["baseline", "validate", "--quiet"]) == 0
    capsys.readouterr()
    assert main(["baseline", "list", "--json", "--quiet"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["baseline_version"]
    assert payload["classes"]


def test_cli_report_html(tmp_path: Path, epyc_hardware, capsys) -> None:
    data = sample_run(epyc_hardware)
    source = tmp_path / "run.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "report.html"
    code = main(
        ["report", "--input", str(source), "--format", "html", "--out", str(out), "--quiet"]
    )
    assert code == 0
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    assert "svbench" in text
    assert "<canvas" in text


def test_cli_compare(tmp_path: Path, epyc_hardware, capsys) -> None:
    left = sample_run(epyc_hardware)
    right = sample_run(epyc_hardware)
    right["run_id"] = "right"
    right["score"]["composite"] = 88.0
    left_path = tmp_path / "a.json"
    right_path = tmp_path / "b.json"
    left_path.write_text(json.dumps(left), encoding="utf-8")
    right_path.write_text(json.dumps(right), encoding="utf-8")
    code = main(["compare", str(left_path), str(right_path), "--no-color", "--quiet"])
    captured = capsys.readouterr()
    assert code == 0
    assert "Composite" in captured.out
    assert "A 82.4" in captured.out


def test_cli_baseline_add_from_run(tmp_path: Path, epyc_hardware, capsys) -> None:
    data = sample_run(epyc_hardware)
    source = tmp_path / "run.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    target = tmp_path / "local.yaml"
    code = main(
        [
            "baseline",
            "add",
            "--from",
            str(source),
            "--class-id",
            "lab-epyc",
            "--name",
            "Lab EPYC",
            "--kind",
            "cpu",
            "--file",
            str(target),
            "--quiet",
        ]
    )
    assert code == 0
    assert target.is_file()
    capsys.readouterr()
    assert main(["baseline", "validate", str(target), "--quiet"]) == 0
    capsys.readouterr()
    assert main(["baseline", "list", "--file", str(target), "--json", "--quiet"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert any(cls["id"] == "lab-epyc" for cls in listed["classes"])


def test_cli_destructive_requires_token(capsys) -> None:
    code = main(
        [
            "run",
            "--root",
            str(EPYC),
            "--only",
            "storage",
            "--destructive",
            "--disk-device",
            "/dev/nvme0n1",
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "confirm" in captured.err.lower()
