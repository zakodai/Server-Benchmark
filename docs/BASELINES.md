# Baseline database

The baseline database is the reference against which svbench scores are computed. It is
versioned YAML, editable, and deliberately explicit: every expected value carries a p5-p95
band, direction, unit, methodology note and provenance.

---

## 1. Location and loading

- Packaged seed: `src/svbench/baselines/data/baseline-v1.yaml`
- Schema: `1`, baseline version `2026.11.2`
- Runtime loading:
  ```python
  load_baseline_db(user_path=None)
  ```
  The seed is always loaded; a `--baseline-file` is merged by class id and metric key on
  top. User classes not in the seed are appended. Category weights from the user file
  override the defaults and are normalized.
- Validate before use:
  ```bash
  svbench baseline validate my-baselines.yaml
  svbench baseline list --file my-baselines.yaml
  ```

Every metric entry must satisfy:

- finite non-negative `expected`, `p5`, `p95`;
- `p5 <= expected <= p95`;
- a valid `direction` (`higher` or `lower`);
- a non-empty `unit`;
- if `workers` is present, ≥ 1;
- if `floor` is present, ≥ 0.

Class ids are unique within a file. CPU classes require `models` or a microarchitecture
family. Confidence is in `[0,1]`.

---

## 2. Class schema

### CPU / memory class

```yaml
- id: amd-epyc-9654-2s-ddr5-4800
  kind: cpu
  name: AMD EPYC 9654
  vendor: amd
  models: ["EPYC 9654"]
  microarchitecture: AMD Zen 4 (Genoa)
  microarchitecture_family: amd-zen4
  sockets: 2
  cores_per_socket: 96
  cores_total: 192
  memory_type: DDR5
  memory_speed_mts: 4800
  confidence: 0.86
  provenance: "Curated editorial range...; provisional until calibrated."
  match:
    environment: bare-metal
  metrics:
    cpu.single.sha256_mb_s:
      expected: 2100
      p5: 1470
      p95: 2730
      direction: higher
      unit: MiB/s
      method: "SHA-256 over 16 MiB via CPython/OpenSSL, one pinned thread"
    mem.latency_ns:
      expected: 120
      p5: 105.6
      p95: 180
      direction: lower
      unit: ns
      method: "dependent-load pointer chase over 256 MiB"
```

The CPU class also carries memory baselines because memory performance is a platform
property, not a per-boot property.

### Storage class

```yaml
- id: storage-nvme-gen4
  kind: storage
  name: Enterprise NVMe PCIe Gen4 x4 (TLC)
  confidence: 0.78
  provenance: "Curated fio reference bands..."
  match:
    device_class: nvme-gen4
  metrics:
    disk.read.rand_4k_q32.iops:
      expected: 750000
      p5: 487500
      p95: 975000
      direction: higher
      unit: IOPS
      method: "fio randread, 4 KiB, iodepth 32, direct=1"
```

Supported device classes: `nvme-gen3`, `nvme-gen4`, `nvme-gen5`, `nvme-generic`,
`sata-ssd`, `hdd-7200`, `usb-storage`, `virtual-disk`, `unspecified`. Unknown NVMe classes
fall back to `nvme-generic` at reduced confidence.

### Network class

```yaml
- id: network-10g
  kind: network
  name: 10 Gb/s Ethernet
  confidence: 0.80
  match:
    link_class: "10g"
    scope: lan
  metrics:
    net.tcp.gbps:
      expected: 9.30
      p5: 5.58
      p95: 9.67
      direction: higher
      unit: Gbps
      method: "iperf3 TCP upload, 4 streams, 10-20 s, LAN"
```

Network classes exist for 100m, 1g, 2.5g, 10g, 25g, 40g and 100g. WAN results are not scored
because the path dominates.

### Metric options

| Key | Meaning |
|---|---|
| `expected` | expected median for the exact standardized workload |
| `p5`, `p95` | expected performance band (p5 lower performance, p95 upper, regardless of direction) |
| `direction` | `higher` or `lower` is better |
| `unit` | must match the measured metric unit exactly |
| `method` | workload description copied into reports |
| `workers` | standard concurrency for the baseline value |
| `per_worker` | scale expected/p5/p95 linearly to the measured worker count |
| `streams` | network streams (documentation) |
| `floor` | override for the higher-is-better zero point (default 0.5 × expected) |
| `weight` | optional override of the benchmark's metric weight |

---

## 3. Seed classes

CPU/memory:

- `amd-epyc-9654-2s-ddr5-4800`
- `amd-epyc-9354-2s-ddr5-4800`
- `amd-epyc-7763-2s-ddr4-3200`
- `amd-epyc-7543-2s-ddr4-3200`
- `amd-epyc-9755-2s-ddr5-6000`
- `intel-xeon-silver-4216-1s-ddr4-2400`
- `intel-xeon-platinum-8380-2s-ddr4-3200`
- `intel-xeon-gold-6338-2s-ddr4-3200`
- `intel-xeon-platinum-8480-2s-ddr5-4800`
- `intel-xeon-gold-6430-2s-ddr5-4800`
- `intel-xeon-platinum-8592-2s-ddr5-5600`
- `ampere-altra-80-1s-ddr4-3200`
- `ampere-altra-max-128-1s-ddr4-3200`
- `aws-graviton3-64-1s-ddr5-4800`
- `aws-graviton4-96-1s-ddr5-5600`

Storage: NVMe Gen3/Gen4/Gen5/generic, SATA SSD, 7200 RPM HDD.
Network: 100 Mb/s through 100 Gb/s.

This is a seed, not a complete hardware compatibility list. Missing models fall back to the
nearest class with reduced confidence; categories below the threshold are left unscored.

---

## 4. Provenance and honesty

The seed values are **curated editorial ranges**, not measurements performed on your fleet.
They are derived from:

- vendor specifications (core count, memory channels, link rates, cache);
- the standardized workloads' expected scaling;
- public benchmark classes for similar server generations;
- intentionally wide p5-p95 bands to reflect SKU/firmware/configuration spread.

Each class carries:

- `confidence` (0.74-0.86 for CPU, 0.55-0.78 for storage, 0.80 for network);
- `provenance` text visible in reports;
- a baseline version and methodology version.

They are marked **provisional** until locally calibrated. The first thing a serious operator
should do is establish local baselines for their fleet and configs. A single host's run is
not a population: it cannot capture production variance.

### Matching and confidence

CPU match quality (before class confidence):

```
0.50 model + 0.18 microarchitecture + 0.10 vendor
+ 0.08 sockets + 0.09 physical cores + 0.05 memory speed
```

Exact requires exact normalized model, sockets equal, cores within 15%. Storage match is
exact class or generic NVMe at 0.55 match quality. Network matches link class exactly or uses
the nearest speed bucket at reduced confidence. Effective confidence = match quality × class
confidence. Default threshold: 0.35.

Model normalization strips vendor prefixes, `(R)/(TM)`, the words CPU/processor, `N-core`
suffixes and `@ x.xxGHz`. That makes `AMD EPYC 9654 96-Core Processor` match `EPYC 9654`.

---

## 5. Calibration protocol

1. Pick a representative host and run standard/deep with clean conditions:
   ```bash
   sudo svbench run --profile deep --only cpu,memory,storage \
     --allow-write --disk-dir /var/tmp --output json --redact
   ```
2. Run at least 3 boots, ideally 5-10 hosts of the same SKU/config.
3. Export the medians from each JSON. Do not use a single outlier run as truth.
4. Set `expected` to the fleet median; set p5/p95 to the 5th/95th percentiles of fleet
   medians (not raw samples, which include run noise).
5. Lower `confidence` when firmware, memory population, cooling or cloud host variation is
   known.
6. Add the class to your local file:
   ```bash
   svbench baseline add --from host-01.json --class-id lab-epyc9654-2s \
     --kind cpu --file ~/.config/svbench/baselines.yaml
   ```
   The helper derives a provisional class (expected = this host's median, p5/p95 = observed
   samples or ±20%). **Edit it** with fleet statistics before relying on it.
7. Validate:
   ```bash
   svbench baseline validate ~/.config/svbench/baselines.yaml
   svbench baseline list --file ~/.config/svbench/baselines.yaml
   ```
8. Use `--baseline-file` on runs or commit a fleet baseline into a configuration package.

Never set expected values to the hardware's theoretical peak when the standardized workload
cannot reach it. Baselines must be measured with the same workload, sizes and concurrency.
For storage, calibrate per drive class, not per individual serial.

---

## 6. Versioning and change control

- Bump `baseline_version` whenever expected values or class metadata change.
- Bump the schema version for structural changes.
- Keep old baseline files for comparisons; record the version in reports.
- Do not compare scores computed against different baseline versions without noting it.
- `svbench compare` reports baseline-version changes.
- When changing a workload, bump the methodology version, not just the baseline version.

---

## 7. Common pitfalls

- **Mixing read-only and write-capable runs.** Coverage differs; write metrics are absent in
  read-only mode. Compare like with like.
- **Single-stream network tests on a 100G NIC.** The baseline expects multi-stream LAN
  throughput; a single stream may be CPU-limited.
- **Different queue depths.** The baseline is keyed by QD. Deep profiles add unscored QDs.
- **NVMe cache/throttling.** Short write bursts can exceed sustained performance. Deep runs
  and drive temperature are recorded; use the sustained results.
- **Memory population.** One DIMM per channel has lower bandwidth than a fully populated
  server even with the same type/speed. The baseline class may not capture this; use local
  calibration.
- **Virtualized storage.** A cloud volume's baseline is not a physical NVMe class. Treat
  generic/virtual classes as low-confidence or add a local class.
