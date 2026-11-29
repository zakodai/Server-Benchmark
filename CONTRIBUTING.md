# Contributing

svbench is a measurement tool first. Changes that make numbers prettier at the cost of
truth, safety or reproducibility will be rejected.

## Before opening a PR

```bash
pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
mypy src/svbench
pytest -q
```

- Python 3.11+.
- Add tests for new logic. Hardware-dependent tests must use `tests/fixtures` and
  `FakeRunner`, not the contributor's machine.
- Do not change metric keys, workload sizes, scoring formulas, penalty rules or baseline
  expectations without updating:
  - `docs/scoring.md` / `docs/methodology.md`;
  - `METHODOLOGY_VERSION` in `src/svbench/__init__.py` if scores become incomparable;
  - the baseline version and provenance.
- Keep the HTML report self-contained. Do not add CDN scripts, remote fonts or telemetry.
- Never add a scored metric without a documented baseline entry and raw-sample collection.
- Preserve non-destructive defaults. Any write path needs explicit opt-in, cleanup and
  tests/fixtures for the refusal paths.
- Avoid `shell=True`. External commands are argv lists with timeouts.
- Prefer `HostFS` for discovery paths so the test suite stays portable.

## Adding a hardware baseline

Follow `docs/BASELINES.md`. Baselines must come from the standardized workload and a
representative sample. Do not use vendor "up to" throughput or a single uncalibrated run as
the population median. Mark provisional/local classes clearly.

## Security / safety issues

If you find a path that can write user data without explicit opt-in or bypass the destructive
guards, stop and report it privately to the maintainers before opening a public issue.
