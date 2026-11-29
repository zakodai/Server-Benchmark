# Scoring formula

This document is the normative description of svbench score computation (scoring engine
version 1, methodology 1.0). It is deliberately mechanical: no machine learning, no hidden
weights, no unmeasured values.

---

## 1. Inputs

For detected hardware `H`, the scorer loads:

- category weights `W = {cpu: 0.35, memory: 0.20, storage: 0.25, network: 0.10, system: 0.10}`
  from the baseline database (normalized to sum to 1);
- a matched baseline class per category with confidence `C_match` in `[0,1]`;
- for every scored metric `m`: measured median `x`, direction, unit, weight `w_m`, raw
  samples, and stats (CV, n); a baseline entry with expected median `E`, p5 and p95.

Metrics with `scored=false`, weight 0, no baseline entry, a direction/unit mismatch, or a
baseline below the confidence threshold are not scored. They remain in the report.

---

## 2. Baseline matching confidence

CPU/memory classes:

```
model    0.50   exact normalized model 1.0; substring 0.88; else 0
micro    0.18   same microarchitecture family 1.0; else 0
vendor   0.10   vendor present in host vendor string
sockets  0.08   min/max ratio of socket counts
cores    0.09   min/max ratio of physical core counts
memory   0.05   min/max ratio of memory speed
match     = Σ components
C_match   = match × class_confidence
```

Exact means exact model **and** sockets **and** physical-core ratio ≥ 0.85. Confidence labels:
High ≥ 0.80, Medium ≥ 0.55, Low below. Categories below `--baseline-min-confidence`
(default 0.35) are not scored. Storage matches by device class (generic NVMe fallback
available); network by NIC link-speed class. Match confidence and differences are printed and
stored.

Nearest-class comparisons are **not** numerically adjusted for core/socket differences except
for metrics explicitly marked `per_worker`.

---

## 3. Metric normalization

Headroom is `1.25`.

### Higher-is-better

```
floor = baseline.floor, else 0.5 × E
r     = clamp((x - floor) / (E - floor), 0, 1.25)
raw   = 100 × r
```

At `x = E`, raw = 100. At `x = floor`, raw = 0. Performance above E earns up to 125 raw
points.

### Lower-is-better (latency, loss, jitter, retransmits)

```
if E > 0:
    r = clamp((2E - x) / E, 0, 1.25)
else:  # zero-expected metrics such as retransmits
    ceiling = p95 if p95 > 0 else max(x, 1)
    r = clamp(1 - x / ceiling, 0, 1.25)
raw = 100 × r
```

Thus a latency at the expected value scores 100; at half the expected latency, 125; at twice
the expected latency, 0. For zero-expected counters, zero measured counts scores 100 and the
p95 bound scores 0.

### Per-worker scaling

If a baseline metric declares `per_worker: true` and `workers: N`, and the measured metric
records `workers: n`, then `E`, p5 and p95 are multiplied by `n / N` (bounded to 0.05..4).
This applies to aggregate CPU SHA-256 and memory copy, where concurrency is standardized but
small hosts have fewer CPUs. The scaling is recorded in the metric note.

### High variance

For metrics with at least 3 samples and CV > 10%:

- raw credit is capped at 100 (no above-baseline bonus);
- effective weight is multiplied by `max(0.5, 0.10 / CV)`;
- metric confidence is multiplied by `max(0.40, 0.10 / CV)`;
- a `high_variance` deduction explains the effect.

No samples are silently removed beyond the documented outlier rule.

---

## 4. Category score

Only scored metrics with positive effective weight contribute.

```
category_score = min(100, Σ raw_i × effective_weight_i / Σ effective_weight_i)
```

Raw values up to 125 allow a category to remain at 100 when one metric is slightly below
expected while others exceed it. The category is capped at 100.

**Coverage** for a category is:

```
coverage = covered_scored_metrics / baseline_metrics_in_category
```

It is clamped to 1. It measures how much of the class's documented metric set was actually
measured (for example read-only storage covers no writes; a compilerless host omits native
memory metrics). Coverage does not award points, but it lowers overall confidence.

---

## 5. Composite score

Let `P` be the categories with a computed score (system is always included when hardware was
discovered; a category with no covered metric is excluded). Then:

```
composite_pre = Σ_{c∈P} category_score_c × W_c / Σ_{c∈P} W_c
composite     = clamp(composite_pre - thermal_penalty, 0, 100)
```

Missing categories are renormalized away, and the report states the effective weights and
global coverage. A global coverage of 1 would require CPU, memory, storage read+write,
network LAN/UDP, and system metrics all to be measured.

If no performance category (CPU, memory, storage, network) can be scored, the composite is
`0` and `valid=false`; the system rubric alone is not a performance score.

### Thermal penalty (global)

Across all benchmark results:

```
events  = Σ (core_throttle_delta + package_throttle_delta)
peak    = max observed package/core temperature
event_p = 0 if events = 0 else min(12, 3×log2(1+events) + 2)
threshold = critical_temp - 10 °C, else 90 °C
temp_p  = min(5, max(0, (peak - threshold)/2))
penalty = min(15, event_p + temp_p)
```

The penalty and its evidence are reported. If the user explicitly disabled turbo, it is not
treated as a governor/turbo defect, although thermal observations still count.

### SMART cap

If the tested storage device reports failing SMART health, the storage sub-score is capped at
40 (before the composite). The cap and the original score are explained. Unknown SMART health
does not cap the score.

### Virtualization

No extra deduction is made. When the host is virtualized and the matched CPU class is
bare-metal, the report computes an observed shortfall over CPU/memory/storage metrics:

```
ratio = Σ min(1, raw_i/100) × weight_i / Σ weight_i
virtualization_tax = (1 - ratio) × 100
```

This is labeled an observed shortfall, not a measured hypervisor overhead, because it also
includes hardware/SKU differences.

---

## 6. System/efficiency rubric (10%)

This sub-score is a documented compliance rubric over measured host state. It is not a
synthetic throughput score, and it is reported separately from performance categories.

| Factor | Weight | 100 points | Partial values |
|---|---:|---|---|
| Governor | 35% | all policies `performance` | mixed performance 90; schedutil 75; ondemand/conservative 65; powersave 30; unknown 50 |
| Turbo/boost | 15% | enabled; or explicitly disabled by `--turbo off` (intentional condition) | disabled unexpectedly 20; unknown 75 |
| Background load | 25% | `load1 / effective_cores` near 0 | `100 × (1 - (load1/effective_cores)/0.5)`, floor 0 |
| CPU steal | 15% | ≤ 0.5%, or bare metal with no hypervisor detected | ≤2%: 85; ≤5%: 55; ≤10%: 25; >10%: 0 |
| Memory headroom | 10% | ≥20% available | linear from 100 at 20% to 0 at 5% |

Available factors are renormalized by their weights; missing factors lower coverage. The
run's preflight refuses load above 50% of effective CPUs unless `--force`. Governor/turbo
losses are therefore reflected once, in this sub-score; they are not subtracted again from the
composite. Deduction entries show the approximate composite impact for transparency but are
marked "embedded".

---

## 7. Confidence interval and label

### 95% CI

For 1500 deterministic bootstrap iterations (seed from `--seed`, default `0x5B3E`):

1. For each scored metric with at least two samples, draw one sample with replacement; with
   one sample use its value.
2. Recompute metric ratios, category scores, storage SMART cap, category renormalization and
   thermal deduction.
3. Take the 2.5th and 97.5th percentiles of the resulting composites.

The interval is then widened by:

```
(1 - match_quality) × 8  +  (1 - global_coverage) × 5  +  (1 - sample_quality) × 2
```

where `match_quality` is the coverage-weighted mean baseline confidence,
`sample_quality` is the effective-weight fraction of metrics with ≥3 samples (2 samples 0.6,
1 sample 0.3), and values are clamped to `[0,100]`.

### Confidence score and label

```
confidence_score = 0.35×match_quality
                 + 0.25×global_coverage
                 + 0.20×variance_quality
                 + 0.20×sample_quality
                 - 0.10 if thermal_penalty > 0
```

`variance_quality` per metric with ≥3 samples: CV ≤5% 1.0, ≤10% 0.7, ≤25% 0.4, else 0.2.

Label:

- **High:** confidence_score ≥ 0.72 **and** CI width ≤ 8 points **and** valid;
- **Medium:** ≥ 0.48, width ≤ 16, valid;
- **Low:** otherwise.

A "High" label still describes this run, not the whole fleet. Repeat on multiple boots for
procurement decisions.

---

## 8. Worked example

A 2S EPYC 9654 matches the exact class at confidence 0.86. CPU baseline SHA-256 expected 2100
MiB/s, measured 1864:

```
floor = 1050
r     = (1864 - 1050) / (2100 - 1050) = 0.7752
raw   = 77.52
```

With zlib 82.7, prime 79.8 and aggregate SHA-256 41.4, the CPU weighted category is 64.0
(weights 0.35/0.35/0.15/0.15). If memory scored 30.0 (native metrics absent; coverage 0.5)
and system 99.1, and no storage/network were tested:

```
present weight = 0.35 + 0.20 + 0.10 = 0.65
composite_pre = (64.0×0.35 + 30.0×0.20 + 99.1×0.10) / 0.65 = 60.0
```

No thermal events or SMART failure, so the composite is 60.0. Global coverage is
`(1.0×0.35 + 0.5×0.20 + 0.85×0.10) / 1.0 = 0.535`; the bootstrap CI is widened for the
missing categories and the medium-confidence match. The report explains the metric
shortfalls and recommends storage/network endpoints and more runs.

Every intermediate value in this example is stored in the JSON (`metric_scores`,
`subscores`, `deductions`, `composite_ci_*`).

---

## 9. What is not done

- No synthetic "bonus" points from hardware specs, TDP, core count or marketing names.
- No ML model, proprietary normalization or hidden weighting.
- No penalty because a host is virtualized; only an observed shortfall is shown.
- No silent imputation of missing metrics.
- No disk writes without explicit opt-in.
- No score without a baseline entry for every scored metric.

If a baseline is missing or below confidence, the category is omitted and the remaining
weights are renormalized; the report says so. This is deliberate: a plausible-looking score
from guessed values would be worse than no score.
