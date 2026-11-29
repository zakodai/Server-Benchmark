# svbench methodology

This document describes what `svbench` measures, how it controls the environment, how
statistics are computed, and what the results can and cannot prove. The scoring math is in
[scoring.md](scoring.md); baseline provenance and calibration are in
[BASELINES.md](BASELINES.md).

Version: methodology `1.0` (svbench 0.1.0). Scores produced under different methodology
versions must not be compared without noting the change.

---

## 1. Principles

1. **Measure, never invent.** Every scored value is a measured median with raw samples in
   the JSON. Every expectation is a documented baseline entry.
2. **Non-destructive by default.** Read-only discovery and read-only storage tests unless
   the operator explicitly enables temporary writes or destructive raw writes with a token.
3. **Reproducibility first.** Fixed workloads and sizes, warm-up, monotonic clocks,
   deterministic outlier rules, CPU affinity, recorded governor/turbo/load/tool versions,
   and full environment provenance.
4. **Show uncertainty.** Run-to-run variance, baseline-match quality, coverage and single
   samples all reduce confidence and widen the 95% interval.
5. **Degrade honestly.** Missing tools, permissions and sensors produce clear skips and
   warnings; no fake neutral values are injected into the benchmark.

---

## 2. Run lifecycle

1. Parse and validate CLI options **before** touching the host. Destructive mode requires
   `--confirm DESTROY`.
2. Load and validate the packaged baseline database plus any `--baseline-file`.
3. Discover hardware/environment using read-only `/proc`, `/sys`, DMI and optional tools.
4. Preflight:
   - require a supported Linux probe root;
   - refuse if 1-minute load exceeds `0.5 x effective CPUs` unless `--force`;
   - for destructive storage, verify the target is a block device, not mounted, not the root
     disk, and the confirmation token matches.
5. Create a checkpoint and work directory. If resuming, verify the hardware fingerprint and
   reuse successful/partial benchmark results; retry failed, invalid or skipped benchmarks.
6. Apply tuning (governor **performance** if root and permitted; optional turbo change; nice
   -20 when permitted). Original values are restored in `finally` and via `atexit`.
7. Execute benchmarks. Each stage gets a thermal sampler (1 Hz), RAPL snapshots, load
   metadata and a wall-clock duration. A benchmark exception is recorded, never propagated
   as a run crash. The checkpoint is atomically rewritten after each stage.
8. Score using the baseline-relative engine. A scoring failure still preserves and reports
   the raw measurements.
9. Write JSON/HTML and print the terminal report. On success the checkpoint is deleted; on
   interrupt/failure it remains for `--resume`.

Exit codes: `0` complete and valid score, `1` incomplete/partial/no valid score, `2` option
error, `3` precondition, `4` safety refusal, `5` baseline error, `130` interrupt.

---

## 3. Hardware discovery

All paths are read through a `HostFS` abstraction so tests can point at a captured sysroot.
Discovery never writes.

### CPU

- `/proc/cpuinfo`: model, vendor, family/model/stepping, microcode, flags, cache size,
  physical package/core ids, SMT siblings.
- `lscpu -J` when available as a cross-check/fallback.
- sysfs: cpufreq base/min/max/current, governor, scaling driver, boost/no_turbo,
  per-cache level/type/size/shared CPUs, NUMA nodes, thermal throttle counters.
- Microarchitecture decoding uses curated model-name patterns first, then CPUID family/model
  fallback. Unknown is reported as unknown. TDP is a curated informational value and is
  never used in scoring.
- Feature flags include AVX, AVX2, AVX-512F/BF16/VNNI, AMX, AES, SHA-NI, SVE/SVE2, ASIMD,
  FMA and hypervisor.
- `cores_per_socket` is derived from unique package/core pairs where possible, otherwise
  from `lscpu` or `cpu cores x sockets`; confidence is recorded.

### Memory

- `/proc/meminfo` totals, availability, swap and hugepages.
- `/sys/devices/system/node/node*/meminfo` and cpulist for NUMA sizes.
- `dmidecode -t 16 -t 17` (root) for DIMM type, speed, configured speed, slots, ECC and
  module details. Channel count is inferred from DIMM locator letters only when plausible,
  and the source is annotated.
- ECC may be inferred from EDAC presence if SMBIOS is unavailable, with a warning.

### Storage

- `/sys/block/*` (loop/ram/zram/floppy/SR skipped): model, vendor, firmware, serial,
  rotational, logical/physical sector sizes, scheduler, size.
- NVMe PCIe current link speed/width ascending from the controller; transport inferred from
  sysfs and `lsblk -J`.
- `/proc/mounts` and `lsblk` for filesystems, mountpoints and mount options; root device
  detection.
- SMART via `smartctl --json` (health, temperature, power-on hours, NVMe wear, ATA
  reallocated/pending sectors).
- Device class: `nvme-gen3/4/5/generic`, `sata-ssd`, `hdd-7200`, `usb-storage`,
  `virtual-disk`, `unspecified`.

### Network and platform

- `/sys/class/net/*`: state, speed, duplex, MTU, MAC, driver, PCI slot/link, virtual flag.
- `ethtool -i/-k/-S` when available for driver/offloads/supported modes.
- `lspci -D -mm` for NIC model mapping.
- DMI: vendor/product/board/BIOS/chassis/serial/UUID; BMC/IPMI presence; optional
  `ipmitool mc info`; cloud provider markers.
- Virtualization: CPUID hypervisor flag, `/sys/hypervisor/type`, DMI markers, systemd-detect
  virt, container markers (`/.dockerenv`, cgroup paths, environment), cgroup v1/v2 CPU
  quota, memory limit, cpuset and affinity.
- Thermals: hwmon (`coretemp`, `k10temp`, NVMe, board), thermal zones, `sensors -j`
  fallback, RAPL domains, package/core throttle counts. CPU critical temperature is chosen
  from CPU sensors, not from an NVMe sensor.

### OS/environment

Distribution, kernel, cmdline, init, uptime/btime, load, relevant sysctls (swappiness, THP,
NUMA balancing, TCP congestion/window/timestamps, aio, file-max), vulnerability mitigations,
tuned profile, ASLR, hugepages, tool versions, Python/OpenSSL/zlib versions, root state and
effective CPU count after affinity/cgroup limits.

---

## 4. Environmental control

| Control | Behaviour |
|---|---|
| CPU governor | Default: set every writable policy to `performance` when root and available; original values restored. `--no-tune` disables. |
| Turbo | `--turbo on/off` writes `no_turbo`/`boost` when present and restores. Default keeps firmware. Explicitly disabling turbo does not count as a system-efficiency defect. |
| Priority | `nice -20` when permitted; failure is a warning. `--realtime` additionally attempts SCHED_FIFO priority 50 and restores the previous scheduler policy. Use it only on dedicated benchmark hosts. |
| Pinning | Single-thread work is pinned to one allowed CPU; multi-process/thread work is spread across allowed CPUs (round-robin). `--no-pin` disables. |
| Affinity | Respected from `sched_getaffinity` and cgroup cpuset. Effective core count is the minimum of affinity, CPU quota and detected topology. |
| Background load | Refuse when load1 > 0.5 x effective CPUs unless `--force`. Load is recorded in each result. |
| Warm-up | A separate warm-up run per workload is executed and discarded before measured runs. Each workload's `metadata.warmup_runs` records it. |
| Cache control | fio uses `direct=1` by default; a deep buffered comparison is unscored. `--drop-caches` optionally syncs and drops page caches (root). |
| Thermal monitor | Sampled at 1 Hz during each stage: package/core temperature, average frequency, core and package throttle counters. RAPL energy is sampled before/after for average watts. |
| ASLR | Recorded (`kernel.randomize_va_space`); not changed, because changing it safely requires a re-exec and mainly affects process startup, not steady-state throughput. |
| Monotonic time | Throughput and latency use `time.perf_counter`/`CLOCK_MONOTONIC`. Wall timestamps are only metadata. |

Tuning is not applied in `--dry-run`. All restorations are best-effort and warnings are
reported if the host refuses a change.

---

## 5. Sampling and statistics

For each metric:

1. Run one or more unmeasured warm-up iterations (profile-dependent, normally one).
2. Execute `N` measured runs (default 5 for standard, 7 for deep).
3. Validate each sample (finite, non-negative where applicable, within a documented sanity
   envelope). Invalid samples are discarded with a warning.
4. Remove outliers:
   - Tukey IQR with fences `Q1 - 1.5 IQR` / `Q3 + 1.5 IQR` for n >= 4;
   - MAD (3.5 scaled MAD) when IQR is degenerate or explicitly requested;
   - never remove from fewer than 4 samples.
5. Compute median (reported metric value), mean, sample standard deviation (`ddof=1`),
   coefficient of variation, min/max, p50/p95/p99 (linear interpolation, Hyndman-Fan type 7),
   MAD, standard error and outlier count.
6. If fewer than 3 samples remain, confidence is reduced. If every run fails, the metric is
   omitted and the benchmark is marked failed/partial rather than fabricated.

Some workloads report an additional per-operation percentile computed inside each measured
run (for example fio latency p50/p95/p99/p99.9). Those percentiles are themselves sampled
across runs; the reported value is their across-run median, and the raw per-run percentiles
are retained.

### Network latency

TCP connect RTT performs one warm-up connection then 11 measured connects. ICMP ping is
informational (rate limiting, ICMP policy and DNS can distort it). UDP jitter/loss come from
iperf3's receiver summary.

### Storage

- fio is the load generator, invoked with JSON output, `--time_based`, a per-run duration,
  and `--allow_file_create=0`.
- Read workloads always carry `--readonly`.
- Queue depth is fio `iodepth` with `libaio`; one job.
- Sequential jobs use 1 MiB blocks; random jobs use 4 KiB; mixed uses 70/30 read/write.
- Latency percentiles are fio's `lat_ns.percentile` values divided by 1000 -> microseconds.
- If O_DIRECT fails, the workload is retried buffered and the result is flagged; buffered
  numbers are not directly comparable to direct-I/O baselines.
- Write workloads run only for a brand-new temp file or an explicitly destructive raw
  device. The temp file preallocation ("fill") rate is recorded as an unscored metric.

### Memory

- Copy bandwidth uses libc `memmove` over real anonymous pages (sources are dirtied first,
  avoiding zero-page sharing). Single-thread uses a 256 MiB buffer; aggregate uses 16
  threads with independent 16 MiB buffers (or fewer on small hosts). The source-byte rate is
  reported (one read + one write of actual traffic).
- Native pointer-chase latency and STREAM triad use the bundled C11 probe, compiled with
  `-O2`, cached by source/compiler hash. Dependency-chain latency is not measurable in a
  Python loop; if no compiler exists, these metrics are omitted rather than faked.
- Deep profiles repeat a short copy test pinned to each NUMA node (unscored).

### CPU

- Single-thread SHA-256 over a 16 MiB deterministic buffer through `hashlib`/OpenSSL.
- Aggregate SHA-256 with 16 worker processes (or fewer available CPUs), each pinned to an
  allowed CPU, using a fixed per-worker workload. Concurrency is recorded and the scorer
  scales the baseline linearly for the actual worker count.
- zlib level 6 over a deterministic 8 MiB JSON-like compressible corpus.
- CPython prime sieve below 2,000,000 (integer/branch workload; unscored only if no
  baseline is available).
- Corpus hashes are stored in the result metadata.
- Optional sysbench `cpu --cpu-max-prime=20000` is reported as an unscored corroborating
  metric. If you add a baseline for `cpu.sysbench.events_s`, it becomes scorable.
- Deep profiles add application-like JSON parsing and regex scanning, plus `perf stat` IPC,
  cache-miss and branch-miss rates around a fixed SHA-256 workload. These are informational:
  they are highly workload-specific and have no shipped baseline.

### System probes

fork+wait rate, pipe and AF_UNIX socketpair throughput, file create+unlink rate, one-byte
pipe ping-pong rate, context switches during the probe window, and epoll readiness event
rate. These are informational and are **not** used to fabricate a performance score; the
system sub-score is the explicit efficiency rubric in [scoring.md](scoring.md).

---

## 6. Reproducibility record

Every run JSON contains:

- svbench version, methodology version, schema version, run id, timestamp, profile and all
  CLI options;
- hardware fingerprint and full discovered hardware;
- Python/OpenSSL/zlib versions and external tool versions/paths;
- kernel, cmdline, sysctls, tuned profile, governor, turbo, load, affinity, root state;
- per benchmark: status, run counts, target/workload parameters, corpus hashes, command
  lines, fio/iperf tool versions, raw samples, statistics, warnings, thermal timeline and
  RAPL power.

`--redact` removes identifiers for sharing. Keep the unredacted file for internal audits if
policy permits.

---

## 7. Checkpoints and resume

Checkpoints are written atomically (temp file + fsync + rename) after each stage to the
state directory (`--state-dir`, default XDG state / `%LOCALAPPDATA%`). `--resume [id|path|latest]`:

- loads the checkpoint schema;
- compares the fresh hardware fingerprint (unless `--force`);
- restores only successful/partial benchmark results;
- retries failed/invalid/skipped stages;
- keeps a warning if the profile changed.

This allows long deep runs to survive SSH disconnects without mixing results from different
machines.

---

## 8. Validity and threats

- **Baseline mismatch.** A nearest class is not a measurement of the same SKU. Confidence
  and CI reflect this; low-confidence categories are not scored.
- **Microarchitecture / firmware differences.** SMT, turbo limits, power caps, microcode,
  BIOS settings and NUMA layout can cause large legitimate variation.
- **Python/OpenSSL versions.** SHA-256 and zlib use the platform's C libraries; versions are
  recorded and baselines assume a modern CPython 3.11/OpenSSL 3 build. Prime-sieve results
  are interpreter-sensitive.
- **Cloud noisy neighbours.** Load average may be host-wide; steal time is measured where
  available. Virtualization shortfall is reported, not deducted.
- **Storage caching.** O_DIRECT plus a unique temp file for writes minimizes cache effects.
  A regular-file read test on a filesystem that ignores O_DIRECT is flagged buffered.
- **Network path.** Only the user endpoint is tested. WAN results are unscored. Switch
  buffers, offloads, MTU and CPU frequency/power can change results.
- **Thermals.** Short runs may not reach steady state; thermal penalties reflect what was
  observed, not a full burn-in. Deep profiles run longer.
- **Deep destructive tests.** Writing a raw unmounted device destroys its contents. Only use
  a scratch device. The guard resolves /dev symlinks and checks /proc/mounts plus sysfs
  holders (LVM/MD/DM), but an exotic storage stack (ZFS pool member, iSCSI target, hardware
  RAID without proper sysfs holders) may not be fully mappable; use a dedicated benchmark
  host or live environment. The guard cannot verify that "unmounted" means "expendable".

A score is a structured, auditable comparison. It is not a warranty of application
performance. Validate against your workload.

---

## 9. Reproducing a result

1. Use the same svbench version and methodology version.
2. Match profile, `--runs`, `--duration`, storage target/queue depths, network endpoint and
   streams.
3. Apply the same governor/turbo/tuning, pinning and load conditions.
4. Prefer within-host A/B comparisons; use `svbench compare` and check the CI overlap.
5. Re-run at least three times on different boots for a procurement decision. A single run
   is a screening measurement, even with a "High" label.

---

## 10. Change control

- Increment the schema version for incompatible JSON shape changes.
- Increment the methodology version for changes to workloads, statistics, scoring formulas,
  or penalty rules. Never compare scores across a methodology change without documentation.
- Increment the baseline version when expected ranges or classes change.
