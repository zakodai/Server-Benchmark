# svbench

**Deep, reproducible Linux server benchmarking with defensible baseline-relative scoring.**

`svbench` measures real CPU, memory, storage, network and system behaviour, discovers the
full hardware/software context, compares the medians against a versioned baseline database,
and explains every point of the resulting 0-100 composite score.

It is not a leaderboard toy: no synthetic "magic" score, no black-box model, and no writes
to a disk unless you explicitly opt in.

> **Status:** 0.1.0 beta. Linux is the supported target. The seed baseline ranges are
> curated editorial estimates, explicitly labeled provisional; calibrate them for your fleet.

---

## Highlights

- **Deep discovery (read-only):** CPU microarchitecture, topology, caches, frequencies,
  governor/turbo, NUMA, features (AVX-512/AMX/SVE), SMBIOS/DMI, memory type/speed/ECC,
  block devices and PCIe link, SMART, NIC driver/link/offloads, BMC/IPMI, virtualization,
  containers, cgroups, thermal sensors, throttling counters, RAPL domains, kernel sysctls.
- **Reproducible benchmarks:** warm-up, configurable repetitions, deterministic outlier
  removal, median/mean/stddev/CV/min/max/p50/p95/p99, monotonic timings, CPU pinning,
  process priority (`nice -20`, optional `--realtime` SCHED_FIFO), optional performance
  governor (restored afterwards), background-load guard, and full environment provenance in
  every result.
- **Baseline scoring:** exact model/socket matching with nearest-class fallback and an
  explicit match-confidence; per-metric 0-125% headroom; category and composite caps;
  thermal, SMART and variance handling; 95% bootstrap confidence intervals.
- **Traceable reports:** terminal, JSON and self-contained interactive HTML (Chart.js is
  vendored inline; no network requests).
- **Safety:** read-only by default; temporary-file writes require `--allow-write`; raw
  device writes require `--destructive --confirm DESTROY` and an unmounted, non-root device
  checked before fio runs.
- **Resumable:** atomic checkpoints after every benchmark; `--resume` retries failed stages
  and reuses successful ones.
- **Extensible:** benchmark plugins via Python entry points.

---

## Install

```bash
git clone https://github.com/zakodai/Server-Benchmark.git
cd Server-Benchmark
python3.11 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
```

### Install on a Linux server

For a dedicated server, install into its own virtualenv and expose only the console
script. The repository can be private; the server needs a GitHub credential (PAT or deploy
key) for a private clone.

```bash
# 1. OS prerequisites (Debian/Ubuntu example)
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip git \
  fio iperf3 smartmontools dmidecode lm-sensors ethtool pciutils \
  util-linux sysbench build-essential iputils-ping

# 2. Clone and install into /opt/svbench
sudo mkdir -p /opt/svbench
sudo chown "$USER":"$USER" /opt/svbench
git clone https://github.com/zakodai/Server-Benchmark.git /opt/svbench/src
python3 -m venv /opt/svbench/venv
/opt/svbench/venv/bin/pip install --upgrade pip
/opt/svbench/venv/bin/pip install /opt/svbench/src

# 3. Put the command on PATH
sudo ln -sf /opt/svbench/venv/bin/svbench /usr/local/bin/svbench
svbench --version
```

Updating later:

```bash
cd /opt/svbench/src
git pull --ff-only
/opt/svbench/venv/bin/pip install --upgrade .
```

Run the first checks as a normal user, then the privileged suite as root:

```bash
svbench discover
svbench run --only cpu,memory --profile quick --output both
sudo svbench run --profile standard --allow-write --disk-dir /var/tmp \
  --output both --redact
```

For a private repository, use a fine-grained GitHub token with read-only repository
contents permission, or add a read-only deploy key to the server. Do not store a token in
the repository or in shell history on a shared host.

For the full storage/network suite on Debian/Ubuntu:

```bash
sudo apt-get install fio iperf3 smartmontools dmidecode lm-sensors ethtool pciutils \
                     util-linux sysbench build-essential iputils-ping
sudo sensors-detect          # optional, for more thermal sensors
```

Optional tools degrade gracefully:

| Capability | Tool | If missing |
|---|---|---|
| Storage matrix | `fio` | storage is skipped (reported) |
| Network tests | `iperf3` plus explicit `--iperf-server` | network is skipped / weight renormalized |
| CPU corroboration | `sysbench` | extra unscored sysbench metric is absent |
| Native latency/STREAM | `cc`/`gcc`/`clang` | latency/triad omitted; copy bandwidth still scored |
| SMART health | `smartctl` | health unknown; scoring still works |
| DIMM type/speed | `dmidecode` (root) | memory details unknown |
| More thermals | `sensors` | sysfs/hwmon sensors are still used |
| Governor/tuning | root + cpufreq | warnings; score reflects current governor |

`svbench` uses `psutil`-free discovery, reads `/proc` and `/sys` directly, and never executes a
shell. All external commands are argv lists with timeouts.

---

## Quick start

```bash
# 1. Inventory the host
svbench discover

# 2. Plan first, without executing or modifying anything
svbench run --profile quick --only cpu,memory --dry-run

# 3. A quick scored run (read-only defaults)
svbench run --profile quick --output both

# 4. Standard run with safe temporary write tests and network
svbench run \
  --profile standard \
  --allow-write --disk-dir /var/tmp \
  --iperf-server 10.0.0.50 --iperf-udp \
  --output both --redact

# 5. Raw-device read-only storage test (requires root; no writes)
sudo svbench run --only storage --disk-device /dev/nvme0n1 --profile deep

# 6. Destructive raw-device writes ONLY on an unmounted, scratch device
sudo svbench run --only storage --disk-device /dev/nvme1n1 \
  --destructive --confirm DESTROY --profile deep --force
```

Outputs default to `svbench-results/`:

```
svbench-results/svbench-20261129T110031Z-abc123.json
svbench-results/svbench-20261129T110031Z-abc123.html
```

Other commands:

```bash
svbench compare before.json after.json [--json-out diff.json]
svbench report --input result.json --format html --out report.html
svbench report --input result.json --format terminal
svbench baseline list
svbench baseline validate [file.yaml]
svbench baseline add --from result.json --class-id my-lab-epyc --kind cpu \
  --file ~/.config/svbench/baselines.yaml
```

---

## What a run does

| Category | Measurements | Scoring notes |
|---|---|---|
| CPU (35%) | single-thread SHA-256, aggregate 16-process SHA-256, zlib-6 compression, prime sieve; optional sysbench; deep scaling sweep, JSON/regex application probes and perf IPC/cache/branch counters (informational) | fixed standardized workloads; versioned baselines |
| Memory (20%) | single/multi-thread `memmove` copy bandwidth; native pointer-chase latency; STREAM triad; deep per-NUMA-node copy | native metrics omitted if no compiler |
| Storage (25%) | fio: seq/random read QD1..64, mixed 70/30, writes when opted in, fsync, direct and buffered | read-only default; SMART failure caps at 40 |
| Network (10%) | iperf3 TCP upload/download, multi-stream, deep bidirectional, UDP loss/jitter; TCP RTT; ping | only user-supplied endpoints; skipped without one |
| System (10%) | fork/pipe/socket/file-create/context-switch/epoll probes; **efficiency rubric** over governor, turbo, load, steal and memory headroom | documented compliance rubric, not synthetic ops |

The composite weights are fixed in the baseline database and renormalized only when a
category could not be measured at all. Every scored metric stores its raw samples, stats,
baseline band and match-confidence in JSON so a reviewer can recompute the score.

Profiles:

| Profile | Runs | Per-stage duration | Notes |
|---|---:|---:|---|
| `quick` | 2 | ~2-5 s | smoke / CI; wide intervals |
| `standard` | 5 | ~4-20 s | default |
| `deep` | 7 | ~8-20 s | extra queue depths, scaling sweep, NUMA, buffered comparison |

---

## Safety model

- **Read-only by default.** `discover` is purely read-only. `run` does not write to a block
  device unless all destructive safeguards pass.
- **Safe temp writes** (`--allow-write`): creates a new uniquely named file in `--disk-dir`
  (never overwrites), checks free space, writes only that file, and deletes it afterwards.
- **Raw reads** are allowed (root only) and use fio `--readonly`.
- **Destructive raw writes** require:
  - `--destructive` **and** `--confirm DESTROY`;
  - an absolute `/dev/...` block device;
  - the device (or any partition or LVM/MD/DM child) not mounted, and not the root device;
  - writes confined to a bounded region starting at least 1 GiB into the device (or 10% on
    unusually small devices).
- Network tests only connect to `--iperf-server`; no host discovery or scanning.
- `--redact` removes serial numbers, MAC addresses, UUIDs and hostnames from JSON/HTML.
- Missing root privileges degrade gracefully; skipped items are explained in the report.

See [docs/methodology.md](docs/methodology.md) for the full protocol.

---

## Scoring in one paragraph

Each scored metric has a documented expected median and p5-p95 performance band. For
higher-is-better metrics the normalized ratio is
`clamp((measured - floor) / (expected - floor), 0, 1.25)`, with `floor = 0.5 x expected`
unless the baseline overrides it. Lower-is-better metrics score 125 at or below half the
expected value and zero at twice it. A metric at the expected median scores 100; the 25%
headroom lets strong metrics compensate within a category, but categories and the composite
are capped at 100. Category weights are 35/20/25/10/10. Thermal throttling deducts up to 15
points; a failing SMART status caps storage at 40; high variance caps credit and reduces
confidence. The 95% CI is a bootstrap over raw run samples, widened for baseline-match and
coverage uncertainty. Full formulas, worked examples and the efficiency rubric are in
[docs/scoring.md](docs/scoring.md).

> **Baseline honesty:** the shipped database is a curated starting point, marked with
> per-class confidence and provenance. Unknown hardware is matched to the nearest class and
> reported as low confidence; if confidence is below the threshold, the category is not
> scored. Add local baselines after collecting a representative fleet sample. A single-host
> `baseline add` is explicitly provisional.

---

## Baseline database

- Versioned YAML: `src/svbench/baselines/data/baseline-v1.yaml` (schema `1`, baseline
  `2026.11.2`).
- Seed CPU classes: Intel Xeon Cascade Lake / Ice Lake / Sapphire Rapids / Emerald Rapids; AMD EPYC
  Milan / Genoa / Turin; Ampere Altra / Altra Max; AWS Graviton3/4.
- Storage classes: NVMe Gen3/Gen4/Gen5/generic, SATA SSD, HDD.
- Network classes: 100 Mb/s through 100 Gb/s LAN.
- CLI: `baseline list`, `baseline validate`, `baseline add`.
- User overrides merge by class id and metric key: `--baseline-file my.yaml`.
- See [docs/BASELINES.md](docs/BASELINES.md) for the schema and calibration protocol.

---

## Architecture

```
src/svbench/
  cli.py                 command line, UX, exit codes
  orchestrator.py        run lifecycle, preflight, checkpoints, reports
  discovery/             CPU, memory, storage, network, platform, virt, thermal, OS, tools
  benchmarks/            framework + CPU, memory, storage (fio), network (iperf3), system
    native/engine.c      compile-on-demand pointer chase + STREAM triad
  baselines/             versioned seed DB, loader, matcher
  scoring/               baseline-relative engine, penalties, bootstrap CI
  reporting/             terminal, JSON, self-contained HTML, compare, redaction
  tuning.py              governor/turbo/nice changes with guaranteed restore
  state.py               atomic checkpoints
tests/                   unit + mocked-hardware integration suite, fixtures
docs/                    methodology, scoring, baselines, plugins
```

- Python 3.11+, typed (`py.typed`), PEP 8/Ruff, mypy strict.
- Runtime dependency: PyYAML. `rich` is optional for the progress UI.
- The only native code is a small, auditable C11 probe compiled at runtime; it opens no
  files and can be disabled by removing the compiler.

---

## Development

```bash
pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
mypy src/svbench
pytest -q
```

The test suite runs on Windows and Linux because discovery uses an injectable filesystem
root. On Windows, read `/proc`/`/sys` fixtures and mocked commands are used; run the real
tool on Linux.

CI: `.github/workflows/ci.yml` (Linux and Windows, Python 3.11-3.13, lint + types + tests).

---

## Limitations

- Seed baselines are **not** measured fleet data. Treat scores as a structured baseline
  comparison, not a vendor benchmark or purchasing guarantee.
- CPU workloads are intentionally simple and reproducible; they do not represent every real
  application. Optional sysbench results are reported but not scored unless you add a
  baseline for them.
- Storage scores depend on fio, the chosen target and direct-I/O support. A temp file on
  another filesystem does not measure the raw device. Read-only runs cover no write
  performance.
- Network scores apply only to LAN scope and the user-supplied endpoint; WAN results are
  reported but not scored.
- Virtualization is reported as an observed shortfall against a bare-metal class, never as a
  synthetic penalty. Compare VM-to-VM for meaningful deltas.
- Thermal/power telemetry depends on firmware and root access. Missing sensors reduce
  coverage/confidence, not the measured performance.
- No benchmark can control noisy neighbours, ECC patrol scrubbing, RAID caches or cloud
  host contention. Use `--force` only when you understand the caveat and always read the
  warnings.

## License

MIT. Chart.js is vendored under its MIT license (`src/svbench/reporting/assets/CHARTJS-LICENSE.md`).
