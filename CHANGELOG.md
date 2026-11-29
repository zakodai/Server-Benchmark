# Changelog

## 0.1.1 — 2026-11-29

- Fixed the deep JSON-parsing workload generating a truncated, invalid JSON corpus.
- Fixed the CPU scaling benchmark reporting the median throughput across thread
  counts instead of the all-worker throughput.
- Corrected Intel Xeon model decoding: `Silver 4216` and other Cascade Lake tiers
  no longer match the broad "Xeon 6" rule, and generation-specific patterns are
  anchored to model tiers.
- Added a curated Intel Xeon Silver 4216 (1S, 16C, DDR4-2400) baseline class,
  including per-worker scaling for VM slices.
- Virtualized guests without exposed cpufreq/turbo are no longer treated as a
  misconfigured bare-metal host in the system-efficiency rubric; host-controlled
  state is scored at 90/85 with an explanation.
- Storage failures now leave the benchmark `partial` instead of being reported
  as `ok`, and failed-benchmark warnings are surfaced in terminal output.
- Minimized the fio command line to options required for the measurement, reducing
  cross-version parsing failures.
- Fixed Linux/Windows mypy platform differences in CI.

## 0.1.0 — 2026-11-29

- Initial release.
