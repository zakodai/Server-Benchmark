"""Self-contained interactive HTML report.

Chart.js is vendored and inlined: opening the report requires no network access
and leaks no telemetry.  All data is embedded from the (optionally redacted) run
JSON.
"""

from __future__ import annotations

import html
import importlib.resources
import json
from pathlib import Path
from typing import Any

from svbench.logging_utils import get_logger

_LOG = get_logger(__name__)

_CATEGORY_LABELS = {
    "cpu": "CPU",
    "memory": "Memory",
    "storage": "Storage",
    "network": "Network",
    "system": "System / efficiency",
}


def _get(data: Any, *path: str, default: Any = None) -> Any:
    current = data
    for key in path:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
        if current is None:
            return default
    return current


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if abs(value) >= 1000:
            return f"{value:,.0f}"
        if abs(value) >= 10:
            return f"{value:.1f}"
        return f"{value:.{digits}f}"
    return str(value)


def _chart_js() -> str:
    try:
        return (
            importlib.resources.files("svbench")
            .joinpath("reporting/assets/chart.umd.min.js")
            .read_text(encoding="utf-8")
        )
    except (OSError, ModuleNotFoundError):
        _LOG.warning("Chart.js asset missing; HTML report will use CSS charts only")
        return ""


def _deductions_rows(score: dict[str, Any]) -> str:
    rows: list[str] = []
    seen: set[str] = set()
    for item in score.get("deductions", []) or []:
        key = f"{item.get('code')}:{item.get('explanation')}"
        if key in seen:
            continue
        seen.add(key)
        points = item.get("points") or 0
        badge = (
            f'<span class="badge bad">−{points:.1f} pts</span>'
            if points
            else '<span class="badge neutral">embedded</span>'
        )
        rows.append(
            f"<tr><td>{badge}</td><td><strong>{esc(item.get('code'))}</strong><br>"
            f"{esc(item.get('explanation'))}"
            + (
                f'<div class="muted">{esc(item.get("evidence"))}</div>'
                if item.get("evidence")
                else ""
            )
            + "</td></tr>"
        )
    return "".join(rows) or '<tr><td colspan="2" class="muted">No deductions.</td></tr>'


def _metric_rows(score: dict[str, Any]) -> str:
    rows: list[str] = []
    for item in score.get("metric_scores", []) or []:
        if item.get("source") == "efficiency-rubric":
            continue
        score_value = float(item.get("score") or 0)
        klass = "good" if score_value >= 85 else "warn" if score_value >= 60 else "bad"
        rows.append(
            "<tr>"
            f"<td>{esc(_CATEGORY_LABELS.get(item.get('category'), item.get('category')))}</td>"
            f"<td>{esc(item.get('name'))}<div class='muted'>{esc(item.get('key'))}</div></td>"
            f"<td class='num'>{esc(_fmt(item.get('measured')))} {esc(item.get('unit'))}</td>"
            f"<td class='num'>{esc(_fmt(item.get('expected')))}</td>"
            f"<td class='num'>{esc(_fmt(item.get('p5')))}–{esc(_fmt(item.get('p95')))}</td>"
            f"<td class='num'><span class='pill {klass}'>{score_value:.0f}</span></td>"
            f"<td class='num'>{float(item.get('cv') or 0)*100:.1f}%</td>"
            f"<td class='num'>{float(item.get('weight') or 0):.3f}</td>"
            f"<td>{esc(item.get('note'))}</td>"
            "</tr>"
        )
    return "".join(rows) or '<tr><td colspan="9" class="muted">No scored metrics.</td></tr>'


def _benchmark_rows(data: dict[str, Any]) -> str:
    rows: list[str] = []
    for result in data.get("benchmarks", []) or []:
        klass = (
            "good"
            if result.get("status") == "ok"
            else "warn"
            if result.get("status") == "partial"
            else "bad"
        )
        rows.append(
            "<tr>"
            f"<td>{esc(result.get('benchmark_id'))}</td>"
            f"<td>{esc(_CATEGORY_LABELS.get(result.get('category'), result.get('category')))}</td>"
            f"<td><span class='pill {klass}'>{esc(result.get('status'))}</span></td>"
            f"<td class='num'>{esc(_fmt(result.get('duration_s'), 1))} s</td>"
            f"<td class='num'>{len(result.get('metrics', []) or [])}</td>"
            f"<td>{esc('; '.join((result.get('warnings') or []) + (result.get('errors') or []))[:300])}</td>"
            "</tr>"
        )
    return "".join(rows)


def _baseline_rows(score: dict[str, Any]) -> str:
    rows: list[str] = []
    for category, match in (score.get("baseline_matches") or {}).items():
        rows.append(
            "<tr>"
            f"<td>{esc(_CATEGORY_LABELS.get(category, category))}</td>"
            f"<td>{esc(match.get('class_name') or match.get('class_id') or 'not matched')}</td>"
            f"<td>{'exact' if match.get('exact') else 'nearest'}</td>"
            f"<td class='num'>{esc(_fmt(match.get('confidence'), 2))} ({esc(match.get('confidence_label'))})</td>"
            f"<td>{esc('; '.join(match.get('differences') or []) or '—')}</td>"
            f"<td>{esc('; '.join(match.get('notes') or []) or '—')}</td>"
            "</tr>"
        )
    return "".join(rows) or '<tr><td colspan="6" class="muted">No baseline matches.</td></tr>'


def _hardware_html(data: dict[str, Any]) -> str:
    hardware = data.get("hardware", {}) or {}
    cpu = hardware.get("cpu", {}) or {}
    mem = hardware.get("memory", {}) or {}
    os_info = hardware.get("os", {}) or {}
    platform = hardware.get("platform", {}) or {}
    virt = hardware.get("virtualization", {}) or {}
    caches = cpu.get("caches", {}) or {}
    features = [name for name, enabled in (cpu.get("features") or {}).items() if enabled]
    storage = hardware.get("storage", []) or []
    network = hardware.get("network", []) or []
    storage_rows = (
        "".join(
            "<tr>"
            f"<td>{esc(disk.get('name'))}</td><td>{esc(disk.get('model'))}</td>"
            f"<td>{esc(disk.get('device_class'))}</td><td class='num'>{esc(_fmt((disk.get('size_bytes') or 0)/1e12, 2))} TB</td>"
            f"<td>{esc(', '.join(disk.get('mountpoints') or []))}</td>"
            f"<td>{esc((disk.get('smart') or {}).get('status'))}</td>"
            "</tr>"
            for disk in storage
        )
        or '<tr><td colspan="6" class="muted">none detected</td></tr>'
    )
    network_rows = (
        "".join(
            "<tr>"
            f"<td>{esc(nic.get('name'))}</td><td>{esc(nic.get('model'))}</td><td>{esc(nic.get('driver'))}</td>"
            f"<td class='num'>{esc(_fmt(nic.get('speed_mbps')))} Mb/s</td><td>{esc(nic.get('state'))}</td>"
            f"<td>{esc(nic.get('pcie_gen'))}x{esc(nic.get('pcie_lanes'))}</td>"
            "</tr>"
            for nic in network
        )
        or '<tr><td colspan="6" class="muted">none detected</td></tr>'
    )
    tools = (data.get("environment", {}) or {}).get("tools", []) or []
    tool_rows = "".join(
        f"<tr><td>{esc(tool.get('name'))}</td><td>{'available' if tool.get('available') else 'missing'}</td>"
        f"<td>{esc(tool.get('version') or tool.get('path') or '')}</td></tr>"
        for tool in tools
    )
    return f"""
    <div class="grid two">
      <div class="card">
        <h3>CPU</h3>
        <dl>
          <dt>Model</dt><dd>{esc(cpu.get('model'))}</dd>
          <dt>Microarchitecture</dt><dd>{esc(cpu.get('microarchitecture'))} <span class="muted">({esc(cpu.get('microarchitecture_source'))})</span></dd>
          <dt>Topology</dt><dd>{esc(cpu.get('sockets'))} socket(s) · {esc(cpu.get('physical_cores'))} physical cores · {esc(cpu.get('logical_threads'))} threads</dd>
          <dt>Clocks</dt><dd>base {esc(cpu.get('base_mhz'))} MHz · max {esc(cpu.get('max_mhz'))} MHz · current {esc(cpu.get('current_mhz'))} MHz</dd>
          <dt>Governor / turbo</dt><dd>{esc(cpu.get('governor'))} / {esc(_fmt(cpu.get('turbo_enabled')))}</dd>
          <dt>Cache</dt><dd>L1d {esc(caches.get('l1d_kib'))} KiB · L2 {esc(caches.get('l2_kib'))} KiB · L3 {esc(caches.get('l3_kib'))} KiB</dd>
          <dt>Features</dt><dd>{esc(', '.join(features) or 'unknown')}</dd>
          <dt>NUMA</dt><dd>{esc(', '.join(str(n.get('node_id')) for n in cpu.get('numa_nodes') or []) or 'single/unknown')}</dd>
        </dl>
      </div>
      <div class="card">
        <h3>Memory &amp; platform</h3>
        <dl>
          <dt>Memory</dt><dd>{esc(_fmt(mem.get('total_gib'), 1))} GiB {esc(mem.get('memory_type'))} {esc(mem.get('speed_mts'))} MT/s</dd>
          <dt>Slots / channels</dt><dd>{esc(mem.get('slots_populated'))}/{esc(mem.get('slots_total'))} · {esc(mem.get('channels'))} channel(s)</dd>
          <dt>ECC / hugepages</dt><dd>{esc(_fmt(mem.get('ecc')))} / {esc(mem.get('hugepages_total'))}</dd>
          <dt>Platform</dt><dd>{esc(platform.get('manufacturer'))} {esc(platform.get('product'))}</dd>
          <dt>BIOS</dt><dd>{esc(platform.get('bios_version'))} ({esc(platform.get('bios_date'))})</dd>
          <dt>BMC / IPMI</dt><dd>{esc(platform.get('bmc_type') or _fmt(platform.get('bmc_present')))}</dd>
          <dt>Virtualization</dt><dd>{esc(virt.get('hypervisor') or 'bare metal')}{esc((' · ' + str(virt.get('container'))) if virt.get('container') else '')}</dd>
          <dt>OS</dt><dd>{esc(os_info.get('distro'))} · kernel {esc(os_info.get('kernel'))}</dd>
          <dt>Tuned</dt><dd>{esc(os_info.get('tuned_profile') or 'none')}</dd>
        </dl>
      </div>
    </div>
    <div class="card">
      <h3>Storage devices</h3>
      <div class="scroll"><table><thead><tr><th>Device</th><th>Model</th><th>Class</th><th>Size</th><th>Mounts</th><th>SMART</th></tr></thead><tbody>{storage_rows}</tbody></table></div>
    </div>
    <div class="card">
      <h3>Network interfaces</h3>
      <div class="scroll"><table><thead><tr><th>Name</th><th>Model</th><th>Driver</th><th>Speed</th><th>State</th><th>PCIe</th></tr></thead><tbody>{network_rows}</tbody></table></div>
    </div>
    <div class="card">
      <h3>External tools</h3>
      <div class="scroll"><table><thead><tr><th>Tool</th><th>Status</th><th>Version / path</th></tr></thead><tbody>{tool_rows}</tbody></table></div>
    </div>
    """


def render_html(data: dict[str, Any]) -> str:
    score = data.get("score") or {}
    composite = score.get("composite") if score.get("valid") else None
    valid = bool(score.get("valid"))
    ci = (
        f"{_fmt(score.get('composite_ci_low'), 1)}–{_fmt(score.get('composite_ci_high'), 1)}"
        if valid
        else "n/a"
    )
    host = data.get("hostname") or _get(data, "hardware", "os", "hostname") or "unknown"
    subscores = score.get("subscores", []) or []
    sub_cards = "".join(
        f"<div class='subcard'><div class='subhead'><span>{esc(_CATEGORY_LABELS.get(sub.get('category'), sub.get('category')))}</span>"
        f"<strong>{float(sub.get('score') or 0):.1f}</strong></div>"
        f"<div class='meter'><i style='width:{max(0,min(100,float(sub.get('score') or 0)))}%'></i></div>"
        f"<div class='muted'>weight {float(sub.get('weight') or 0)*100:.0f}% · coverage {float(sub.get('coverage') or 0)*100:.0f}%</div></div>"
        for sub in subscores
    )
    deductions = _deductions_rows(score)
    recommendations = "".join(f"<li>{esc(r)}</li>" for r in (score.get("recommendations") or []))
    warnings = list(dict.fromkeys((data.get("warnings") or []) + (score.get("warnings") or [])))
    warning_html = "".join(f"<li>{esc(w)}</li>" for w in warnings) or "<li>None.</li>"
    baseline = _baseline_rows(score)
    benchmark_rows = _benchmark_rows(data)
    metric_rows = _metric_rows(score)
    hardware_html = _hardware_html(data)
    chart_source = _chart_js()
    raw_json = html.escape(json.dumps(data, indent=2, ensure_ascii=False))
    data_json = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    score_class = "good" if (composite or 0) >= 85 else "warn" if (composite or 0) >= 65 else "bad"
    explanation = esc(score.get("explanation") or "No score was produced.")
    virtualization = score.get("virtualization_tax")
    virtualization_html = (
        f"<div class='notice'>Observed shortfall vs the matched bare-metal class: <strong>{float(virtualization):.1f}%</strong> "
        "(reported separately, not deducted).</div>"
        if virtualization is not None
        else ""
    )
    score_display = f"{float(composite):.1f}" if valid and composite is not None else "n/a"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="svbench {esc(data.get('tool_version'))}">
<title>svbench {esc(host)} {esc(data.get('run_id'))}</title>
<style>
:root {{
  --bg:#0b0f14; --panel:#121923; --panel2:#182333; --line:#263449; --text:#dbe7f3; --muted:#8aa0b8;
  --accent:#5ee0c0; --accent2:#6aa9ff; --good:#5ee0a0; --warn:#f2c14e; --bad:#ff6b6b;
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:radial-gradient(1000px 500px at 10% -10%, #1a3043 0%, var(--bg) 55%); color:var(--text);
  font:14px/1.5 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; }}
a {{ color:var(--accent2); }}
header {{ padding:28px clamp(16px,4vw,52px) 8px; display:flex; justify-content:space-between; gap:20px; flex-wrap:wrap; align-items:flex-end; }}
h1 {{ margin:0; font-size:24px; letter-spacing:.2px; }}
h2 {{ margin:0 0 14px; font-size:18px; }}
h3 {{ margin:0 0 12px; font-size:14px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted); }}
main {{ padding:12px clamp(16px,4vw,52px) 60px; max-width:1500px; margin:0 auto; }}
.muted {{ color:var(--muted); font-size:12px; }}
.header-meta {{ color:var(--muted); font-size:12px; text-align:right; }}
.hero {{ display:grid; grid-template-columns:minmax(260px, 380px) 1fr; gap:20px; margin:18px 0; }}
.card {{ background:linear-gradient(180deg,var(--panel2),var(--panel)); border:1px solid var(--line); border-radius:14px; padding:20px; margin:16px 0; box-shadow:0 10px 35px rgba(0,0,0,.18); }}
.scorecard {{ display:flex; flex-direction:column; justify-content:center; align-items:center; position:relative; min-height:270px; }}
.scorecard canvas {{ max-width:260px; max-height:260px; }}
.score-center {{ position:absolute; top:50%; left:50%; transform:translate(-50%,-52%); text-align:center; pointer-events:none; }}
.score-center .number {{ font-size:54px; font-weight:800; letter-spacing:-2px; line-height:1; }}
.score-center .of {{ color:var(--muted); font-size:13px; margin-top:6px; }}
.pill {{ display:inline-block; border-radius:999px; padding:2px 9px; font-size:12px; font-weight:650; }}
.pill.good,.badge.good,.pill-good {{ background:rgba(94,224,160,.14); color:var(--good); }}
.pill.warn,.badge.warn,.pill-warn {{ background:rgba(242,193,78,.14); color:var(--warn); }}
.pill.bad,.badge.bad,.pill-bad {{ background:rgba(255,107,107,.14); color:var(--bad); }}
.badge.neutral {{ background:rgba(138,160,184,.15); color:var(--muted); }}
.badge {{ display:inline-block; border-radius:6px; padding:2px 8px; font-size:12px; white-space:nowrap; }}
.grid {{ display:grid; gap:16px; }}
.grid.two {{ grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); }}
.subgrid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; }}
.subcard {{ background:var(--panel2); border:1px solid var(--line); border-radius:10px; padding:12px; }}
.subhead {{ display:flex; justify-content:space-between; gap:12px; align-items:baseline; margin-bottom:7px; }}
.subhead strong {{ font-size:20px; }}
.meter {{ height:7px; border-radius:6px; background:#0b121b; overflow:hidden; margin-bottom:7px; }}
.meter i {{ display:block; height:100%; border-radius:6px; background:linear-gradient(90deg,var(--accent2),var(--accent)); }}
.notice {{ background:rgba(106,169,255,.1); border:1px solid rgba(106,169,255,.3); border-radius:8px; padding:10px 12px; margin:10px 0; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th {{ text-align:left; color:var(--muted); font-weight:600; font-size:11px; text-transform:uppercase; letter-spacing:.06em; border-bottom:1px solid var(--line); padding:8px; position:sticky; top:0; background:var(--panel); }}
td {{ padding:8px; border-bottom:1px solid rgba(38,52,73,.7); vertical-align:top; }}
tr:hover td {{ background:rgba(255,255,255,.015); }}
td.num, th.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
.scroll {{ overflow:auto; max-height:520px; }}
.tabs {{ display:flex; gap:8px; flex-wrap:wrap; border-bottom:1px solid var(--line); margin:8px 0 4px; }}
.tab {{ background:transparent; color:var(--muted); border:0; border-bottom:2px solid transparent; padding:10px 14px; cursor:pointer; font-weight:600; }}
.tab.active {{ color:var(--text); border-bottom-color:var(--accent); }}
.panel {{ display:none; }}
.panel.active {{ display:block; }}
dl {{ display:grid; grid-template-columns:170px 1fr; gap:7px 14px; margin:0; }}
dt {{ color:var(--muted); }}
dd {{ margin:0; overflow-wrap:anywhere; }}
ul {{ margin:8px 0; padding-left:22px; }}
li {{ margin:5px 0; }}
pre {{ white-space:pre-wrap; overflow-wrap:anywhere; background:#070b10; border:1px solid var(--line); border-radius:8px; padding:16px; font-size:12px; max-height:600px; overflow:auto; }}
.chartbox {{ position:relative; min-height:320px; }}
footer {{ color:var(--muted); font-size:12px; text-align:center; padding:30px; }}
select {{ background:var(--panel2); color:var(--text); border:1px solid var(--line); border-radius:8px; padding:7px 10px; }}
@media print {{ body {{ background:#fff; color:#111; }} .card {{ box-shadow:none; background:#fff; border-color:#ddd; }} .tabs,.tab {{ display:none; }} .panel {{ display:block !important; }} }}
@media (max-width:900px) {{ .hero {{ grid-template-columns:1fr; }} }}
</style>
</head>
<body>
<header>
  <div>
    <h1>svbench <span style="color:var(--muted);font-weight:400">performance report</span></h1>
    <div class="header-meta">{esc(host)} · {esc(data.get('profile'))} profile · {esc(data.get('created_at'))}</div>
  </div>
  <div class="header-meta">
    run {esc(data.get('run_id'))}<br>
    tool {esc(data.get('tool_version'))} · methodology {esc(data.get('methodology_version'))} · schema {esc(data.get('schema_version'))}
  </div>
</header>
<main>
  <div class="hero">
    <div class="card scorecard">
      <canvas id="scoreGauge" width="260" height="260" aria-label="Composite score"></canvas>
      <div class="score-center">
        <div class="number pill-{score_class}" id="scoreNumber">{score_display}</div>
        <div class="of">out of 100</div>
      </div>
      <div class="muted" style="margin-top:12px">95% CI {ci} · confidence {esc(score.get('confidence') or 'Low')}</div>
    </div>
    <div class="card">
      <h3>Verdict</h3>
      <div style="font-size:16px;margin-bottom:10px">{explanation}</div>
      {virtualization_html}
      <div class="subgrid">{sub_cards}</div>
      <div class="muted" style="margin-top:12px">Baseline coverage {float(score.get('coverage') or 0)*100:.0f}% · baseline version {esc(_get(score,'baseline_matches','cpu','baseline_version',default='?'))}</div>
    </div>
  </div>

  <div class="tabs" role="tablist">
    <button class="tab active" data-panel="overview">Overview</button>
    <button class="tab" data-panel="metrics">Metrics</button>
    <button class="tab" data-panel="baseline">Baseline match</button>
    <button class="tab" data-panel="samples">Samples &amp; thermals</button>
    <button class="tab" data-panel="hardware">Hardware</button>
    <button class="tab" data-panel="raw">Raw JSON</button>
  </div>

  <section class="panel active" id="overview">
    <div class="grid two">
      <div class="card">
        <h3>Category scores</h3>
        <div class="chartbox" style="min-height:300px"><canvas id="categoryChart"></canvas></div>
      </div>
      <div class="card">
        <h3>Deductions &amp; explanations</h3>
        <div class="scroll"><table><tbody>{deductions}</tbody></table></div>
      </div>
    </div>
    <div class="card">
      <h3>Recommendations</h3>
      <ul>{recommendations or '<li>No recommendations.</li>'}</ul>
    </div>
    <div class="grid two">
      <div class="card"><h3>Benchmark stages</h3><div class="scroll"><table><thead><tr><th>Benchmark</th><th>Category</th><th>Status</th><th>Duration</th><th>Metrics</th><th>Notes</th></tr></thead><tbody>{benchmark_rows}</tbody></table></div></div>
      <div class="card"><h3>Warnings</h3><ul>{warning_html}</ul></div>
    </div>
  </section>

  <section class="panel" id="metrics">
    <div class="card">
      <h3>Measured vs baseline</h3>
      <div class="scroll">
        <table>
          <thead><tr><th>Category</th><th>Metric</th><th class="num">Measured</th><th class="num">Expected</th><th class="num">p5–p95</th><th class="num">Score</th><th class="num">CV</th><th class="num">Weight</th><th>Method / notes</th></tr></thead>
          <tbody>{metric_rows}</tbody>
        </table>
      </div>
    </div>
    <div class="card">
      <h3>Metric scores</h3>
      <div class="chartbox"><canvas id="metricChart"></canvas></div>
    </div>
    <div class="card">
      <h3>Measured vs expected (percent of baseline)</h3>
      <div class="chartbox"><canvas id="baselineChart"></canvas></div>
    </div>
  </section>

  <section class="panel" id="baseline">
    <div class="card">
      <h3>Matched baseline classes</h3>
      <div class="scroll"><table><thead><tr><th>Category</th><th>Class</th><th>Match</th><th class="num">Confidence</th><th>Differences</th><th>Notes</th></tr></thead><tbody>{baseline}</tbody></table></div>
    </div>
    <div class="card">
      <h3>Interpretation</h3>
      <p>Every scored value is a measured median compared with a curated expected median and p5–p95 band for this hardware/storage/link class. Exact model matches carry higher confidence than nearest-class matches. A metric at the expected median scores 100; the documented 25% headroom allows strong metrics to compensate within a category, but the composite is capped at 100.</p>
      <p>Thermal throttling is the only global points deduction. SMART failure caps the storage sub-score at 40. High variance reduces metric weight and confidence instead of silently hiding noise. Virtualization is reported as an observed shortfall, not an extra deduction.</p>
    </div>
  </section>

  <section class="panel" id="samples">
    <div class="card">
      <h3>Per-run samples</h3>
      <p class="muted">Select a metric to inspect raw run-to-run measurements and outlier removal.</p>
      <select id="sampleSelect"></select>
      <div class="chartbox" style="min-height:340px"><canvas id="sampleChart"></canvas></div>
    </div>
    <div class="card">
      <h3>Thermal timeline</h3>
      <div class="chartbox" style="min-height:340px"><canvas id="thermalChart"></canvas></div>
    </div>
  </section>

  <section class="panel" id="hardware">
    {hardware_html}
  </section>

  <section class="panel" id="raw">
    <div class="card"><h3>Complete result JSON</h3><pre>{raw_json}</pre></div>
  </section>

  <footer>
    Generated by svbench {esc(data.get('tool_version'))} · data embedded and self-contained · no external requests.<br>
    Scores are only as good as the baseline match; review methodology and scoring documentation before procurement decisions.
  </footer>
</main>
<script id="svbench-data" type="application/json">{data_json}</script>
<script>{chart_source}</script>
<script>
(function() {{
  const DATA = JSON.parse(document.getElementById('svbench-data').textContent);
  const score = DATA.score || {{}};
  const palette = {{text:'#dbe7f3', muted:'#8aa0b8', grid:'rgba(120,145,175,.16)', accent:'#5ee0c0', accent2:'#6aa9ff',
                    good:'#5ee0a0', warn:'#f2c14e', bad:'#ff6b6b', panel:'#121923'}};
  const hasCharts = typeof Chart !== 'undefined';
  const categories = ['cpu','memory','storage','network','system'];
  const labels = {{cpu:'CPU',memory:'Memory',storage:'Storage',network:'Network',system:'System'}};
  const subs = (score.subscores || []).filter(s => categories.includes(s.category));
  function scoreColor(v) {{ return v>=85?palette.good:v>=65?palette.warn:palette.bad; }}

  document.querySelectorAll('.tab').forEach(btn => {{
    btn.addEventListener('click', () => {{
      document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
      document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
      btn.classList.add('active');
      const panel = document.getElementById(btn.dataset.panel);
      if (panel) panel.classList.add('active');
      if (hasCharts) Object.values(Chart.instances || {{}}).forEach(c => c.resize());
    }});
  }});

  if (!hasCharts) {{
    document.querySelectorAll('.chartbox').forEach(el => el.innerHTML = '<p class="muted">Chart.js asset was unavailable; tables contain the same data.</p>');
    return;
  }}
  Chart.defaults.color = palette.text;
  Chart.defaults.borderColor = palette.grid;
  Chart.defaults.font.family = 'ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif';

  const scoreValue = (score.valid && score.composite != null) ? score.composite : 0;
  const gauge = document.getElementById('scoreGauge');
  new Chart(gauge, {{
    type: 'doughnut',
    data: {{datasets:[{{data:[scoreValue, 100-scoreValue], backgroundColor:[scoreColor(scoreValue), 'rgba(120,145,175,.12)'], borderWidth:0, cutout:'78%'}}]}},
    options: {{responsive:true, maintainAspectRatio:true, rotation:-90, circumference:360, plugins:{{legend:{{display:false}}, tooltip:{{enabled:false}}}}}}
  }});

  new Chart(document.getElementById('categoryChart'), {{
    type:'bar',
    data:{{labels:subs.map(s=>labels[s.category]||s.category), datasets:[{{label:'Sub-score', data:subs.map(s=>s.score), backgroundColor:subs.map(s=>scoreColor(s.score)), borderRadius:6, barThickness:26}}]}},
    options:{{responsive:true, plugins:{{legend:{{display:false}}, tooltip:{{callbacks:{{label:c=>c.raw.toFixed(1)+' / 100'}}}}}},
      scales:{{x:{{grid:{{display:false}}, ticks:{{color:palette.muted}}}}, y:{{min:0,max:100,grid:{{color:palette.grid}}, ticks:{{color:palette.muted}}}}}}}}
  }});

  const metrics = (score.metric_scores || []).filter(m=>m.source!=='efficiency-rubric').sort((a,b)=>(a.score||0)-(b.score||0)).slice(0,18);
  new Chart(document.getElementById('metricChart'), {{
    type:'bar',
    data:{{labels:metrics.map(m=>m.name), datasets:[{{data:metrics.map(m=>m.score), backgroundColor:metrics.map(m=>scoreColor(m.score)), borderRadius:5}}]}},
    options:{{indexAxis:'y', responsive:true, plugins:{{legend:{{display:false}}, tooltip:{{callbacks:{{label:c=>c.raw.toFixed(1)+' / 100'}}}}}},
      scales:{{x:{{min:0,max:100,grid:{{color:palette.grid}}, ticks:{{color:palette.muted}}}}, y:{{grid:{{display:false}}, ticks:{{color:palette.text, font:{{size:10}}}}}}}}}}
  }});

  const baselineMetrics = metrics.filter(m => (m.expected || 0) > 0).map(m => {{
    const pct = m.direction === 'lower' ? (m.expected / Math.max(1e-9, m.measured)) * 100 : (m.measured / m.expected) * 100;
    return {{name:m.name, pct:Math.max(0, Math.min(200, pct)), measured:m.measured, expected:m.expected, unit:m.unit}};
  }});
  new Chart(document.getElementById('baselineChart'), {{
    type:'bar',
    data:{{labels:baselineMetrics.map(m=>m.name), datasets:[
      {{label:'measured (% of expected)', data:baselineMetrics.map(m=>m.pct), backgroundColor:baselineMetrics.map(m=>m.pct>=95?palette.good:m.pct>=70?palette.warn:palette.bad), borderRadius:5}},
      {{label:'expected (100%)', data:baselineMetrics.map(()=>100), backgroundColor:'rgba(138,160,184,.18)', borderRadius:5}}
    ]}},
    options:{{indexAxis:'y', responsive:true, plugins:{{tooltip:{{callbacks:{{label:c=>c.dataset.label+': '+c.raw.toFixed(0)+'%'}}}}}},
      scales:{{x:{{min:0,max:180,grid:{{color:palette.grid}}, ticks:{{color:palette.muted, callback:v=>v+'%'}}}}, y:{{grid:{{display:false}}, ticks:{{color:palette.text, font:{{size:10}}}}}}}}}}
  }});

  const metricSamples = [];
  (DATA.benchmarks || []).forEach(b => (b.metrics || []).forEach(m => {{
    if ((m.samples || []).length >= 2) metricSamples.push({{label:m.name + ' (' + m.unit + ')', samples:m.samples}});
  }}));
  const select = document.getElementById('sampleSelect');
  metricSamples.forEach((m,i)=>{{ const o=document.createElement('option'); o.value=i; o.textContent=m.label; select.appendChild(o); }});
  let sampleChart = null;
  function drawSamples(index) {{
    const m = metricSamples[index];
    if (!m) return;
    if (sampleChart) sampleChart.destroy();
    const values = m.samples;
    sampleChart = new Chart(document.getElementById('sampleChart'), {{
      type:'line',
      data:{{labels:values.map((_,i)=>'run '+(i+1)), datasets:[{{label:m.label, data:values, borderColor:palette.accent, backgroundColor:'rgba(94,224,192,.12)', fill:true, tension:.25, pointRadius:4, pointBackgroundColor:palette.accent}}]}},
      options:{{responsive:true, plugins:{{legend:{{display:true}}}}, scales:{{x:{{grid:{{color:palette.grid}}}}, y:{{grid:{{color:palette.grid}}, ticks:{{color:palette.muted}}}}}}}}
    }});
  }}
  if (metricSamples.length) {{ drawSamples(0); select.addEventListener('change', e=>drawSamples(Number(e.target.value))); }}
  else {{ document.getElementById('sampleChart').parentElement.innerHTML = '<p class="muted">No multi-sample metrics to plot.</p>'; }}

  const thermalSets = [];
  (DATA.benchmarks || []).forEach(b => {{
    const samples = (b.thermal || []).filter(s=>s.package_temp_c != null || s.max_core_temp_c != null);
    if (samples.length >= 2) {{
      thermalSets.push({{label:b.benchmark_id, data:samples.map(s=>({{x:s.elapsed_s, y:s.package_temp_c ?? s.max_core_temp_c}})), borderColor:palette.accent2, backgroundColor:'rgba(106,169,255,.08)', tension:.25, pointRadius:0}});
    }}
  }});
  if (thermalSets.length) {{
    new Chart(document.getElementById('thermalChart'), {{
      type:'line', data:{{datasets:thermalSets}},
      options:{{responsive:true, parsing:false, plugins:{{legend:{{display:true, labels:{{color:palette.muted}}}}}},
        scales:{{x:{{type:'linear', title:{{display:true, text:'elapsed seconds', color:palette.muted}}, grid:{{color:palette.grid}}}},
                 y:{{title:{{display:true, text:'°C', color:palette.muted}}, grid:{{color:palette.grid}}, ticks:{{color:palette.muted}}}}}}}}
    }});
  }} else {{
    document.getElementById('thermalChart').parentElement.innerHTML = '<p class="muted">No thermal samples captured.</p>';
  }}
}})();
</script>
</body>
</html>
"""


def write_html(path: Path, data: dict[str, Any], *, redactor: Any = None) -> Path:
    from svbench.reporting.redact import redact_run_dict
    from svbench.state import atomic_write_text

    payload = redact_run_dict(data, redactor) if redactor else data
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, render_html(payload))
    return path
