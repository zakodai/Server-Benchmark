"""Network benchmarks against an explicit, user-supplied iperf3 endpoint.

svbench never enumerates or scans hosts.  If no ``--iperf-server`` is given the
network category is skipped and the composite score is renormalized over the
categories that were actually measured.
"""

from __future__ import annotations

import json
import re
import socket
import time
from collections.abc import Mapping
from typing import Any

from svbench.benchmarks.base import Benchmark, MetricSpec, PlanItem, Sampler, SkippedBenchmark
from svbench.benchmarks.context import RunContext
from svbench.errors import ConfigError
from svbench.logging_utils import get_logger
from svbench.models import BenchmarkResult, make_metric
from svbench.utils.stats import percentile

_LOG = get_logger(__name__)


def _parse_iperf_json(text: str) -> dict[str, Any]:
    start = text.find("{")
    if start < 0:
        raise ValueError("iperf3 produced no JSON")
    payload = json.loads(text[start:])
    if not isinstance(payload, dict):
        raise ValueError("iperf3 JSON is not an object")
    if payload.get("error"):
        raise RuntimeError(str(payload["error"]))
    return payload


def _sum(payload: Mapping[str, Any], direction: str) -> dict[str, Any]:
    end = payload.get("end", {})
    if not isinstance(end, dict):
        return {}
    value = end.get(f"sum_{direction}", {})
    if isinstance(value, dict) and value:
        return value
    block = end.get("sum")
    return block if isinstance(block, dict) else {}


def _num(mapping: Mapping[str, Any], *keys: str) -> float | None:
    current: Any = mapping
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return float(current) if isinstance(current, int | float) else None


def _host_port(server: str, port: int) -> tuple[str, int]:
    host = server.strip()
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    elif host.count(":") == 1:
        maybe_host, maybe_port = host.rsplit(":", 1)
        if maybe_port.isdigit():
            host, port = maybe_host, int(maybe_port)
    if not host or host.startswith("-"):
        raise ConfigError("invalid iperf3 server")
    return host, port


def _cpu_snapshot(fs: Any) -> tuple[int, int] | None:
    text = fs.read_text("/proc/stat") or ""
    for line in text.splitlines():
        if not line.startswith("cpu "):
            continue
        parts = line.split()
        if len(parts) < 5:
            return None
        values = [int(v) for v in parts[1:9] if v.isdigit()]
        if len(values) < 4:
            return None
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return total, idle
    return None


def _cpu_busy_delta(before: tuple[int, int] | None, after: tuple[int, int] | None) -> float | None:
    if before is None or after is None:
        return None
    total = after[0] - before[0]
    idle = after[1] - before[1]
    if total <= 0:
        return None
    return round(100.0 * (total - idle) / total, 2)


def _nic_speed(ctx: RunContext) -> tuple[int | None, str | None]:
    candidates = [n for n in ctx.hardware.network if not n.virtual and n.speed_mbps]
    if not candidates:
        return None, None
    nic = max(candidates, key=lambda n: n.speed_mbps or 0)
    return nic.speed_mbps, nic.name


def _link_class(speed_mbps: int | None) -> str | None:
    if speed_mbps is None:
        return None
    buckets = [
        (100, "100m"),
        (1000, "1g"),
        (2500, "2.5g"),
        (10000, "10g"),
        (25000, "25g"),
        (40000, "40g"),
        (100000, "100g"),
    ]
    nearest = min(buckets, key=lambda item: abs(item[0] - speed_mbps))
    if abs(nearest[0] - speed_mbps) / nearest[0] > 0.2:
        return None
    return nearest[1]


class NetworkBenchmark(Benchmark):
    id = "network.iperf3"
    category = "network"
    name = "Network throughput and latency"
    description = "iperf3 TCP/UDP against an explicit endpoint plus TCP connect RTT"
    external_tools = ("iperf3", "ping")

    def _tool(self, ctx: RunContext) -> str | None:
        tool = ctx.environment.tool("iperf3")
        return tool.path if tool and tool.available else None

    def available(self, ctx: RunContext) -> tuple[bool, str]:
        if not ctx.config.iperf_server:
            return (
                False,
                "no --iperf-server given; network tests are skipped (svbench never scans hosts)",
            )
        if self._tool(ctx) is None:
            return False, "iperf3 is not installed; install it with: apt-get install iperf3"
        return True, ""

    def _base_command(
        self, ctx: RunContext, duration: float, streams: int, extra: list[str]
    ) -> list[str]:
        assert ctx.config.iperf_server is not None
        tool = self._tool(ctx)
        assert tool is not None
        host, port = _host_port(ctx.config.iperf_server, ctx.config.iperf_port)
        return [
            tool,
            "-c",
            host,
            "-p",
            str(port),
            "-t",
            str(max(1, int(round(duration)))),
            "-P",
            str(streams),
            "-J",
            *extra,
        ]

    def plan(self, ctx: RunContext) -> list[PlanItem]:
        streams = ctx.config.iperf_streams or ctx.config.settings.network_streams
        speed, nic = _nic_speed(ctx)
        items = [
            PlanItem(
                description=f"iperf3 TCP upload, {streams} streams, {ctx.duration('network'):g}s per run",
                argv=self._base_command(ctx, ctx.duration("network"), streams, []),
                notes=[
                    f"server: {ctx.config.iperf_server}:{ctx.config.iperf_port}",
                    f"NIC: {nic or 'unknown'}",
                ],
            ),
            PlanItem(
                description="iperf3 TCP download (reverse) and optional bidirectional/UDP corroboration",
                argv=self._base_command(
                    ctx, min(3, ctx.duration("network")), streams, ["--reverse"]
                ),
            ),
            PlanItem(
                description="TCP connect RTT probes to the same explicitly supplied endpoint",
                builtin=True,
            ),
        ]
        if speed:
            items.append(
                PlanItem(
                    description=f"UDP probe at ~85% of detected {speed} Mb/s link speed",
                    notes=["scored UDP loss/jitter only for LAN scope"],
                )
            )
        return items

    def run(self, ctx: RunContext) -> BenchmarkResult:
        if not ctx.config.iperf_server:
            raise SkippedBenchmark("no --iperf-server given")
        if self._tool(ctx) is None:
            raise SkippedBenchmark("iperf3 is not installed")
        result = self.new_result()
        sampler = Sampler(ctx, result)
        duration = ctx.duration("network")
        streams = ctx.config.iperf_streams or ctx.config.settings.network_streams
        speed, nic = _nic_speed(ctx)
        host, port = _host_port(ctx.config.iperf_server, ctx.config.iperf_port)
        result.metadata.update(
            {
                "server": ctx.config.iperf_server,
                "port": ctx.config.iperf_port,
                "streams": streams,
                "scope": ctx.config.network_scope,
                "nic": nic,
                "link_mbps": speed,
                "link_class": _link_class(speed),
                "iperf3": (
                    tool.version if (tool := ctx.environment.tool("iperf3")) is not None else None
                ),
            }
        )

        cpu_before = _cpu_snapshot(ctx.fs)
        upload_command = self._base_command(ctx, duration, streams, [])

        def upload(index: int) -> Mapping[str, float]:
            seconds = duration if index >= 0 else 1.0
            command = self._base_command(ctx, seconds, streams, [])
            outcome = ctx.runner.run(command, timeout=max(30.0, duration * 3 + 30))
            if not outcome.ok:
                raise RuntimeError(
                    outcome.error or outcome.stderr.strip()[-300:] or "iperf3 failed"
                )
            payload = _parse_iperf_json(outcome.stdout)
            sent = _sum(payload, "sent")
            received = _sum(payload, "received")
            gbps = (_num(sent, "bits_per_second") or 0.0) / 1e9
            if gbps == 0.0:
                gbps = (_num(received, "bits_per_second") or 0.0) / 1e9
            retransmits = _num(sent, "retransmits") or 0.0
            return {"net.tcp.gbps": gbps, "net.tcp.retransmits": retransmits}

        scored = ctx.config.network_scope == "lan"
        sampler.measure_multi(
            upload,
            [
                MetricSpec(
                    key="net.tcp.gbps",
                    name="TCP throughput (upload)",
                    unit="Gbps",
                    direction="higher",
                    description=f"iperf3 TCP upload with {streams} streams",
                    weight=0.55,
                    scored=scored,
                    source="iperf3",
                    min_value=0.001,
                    max_value=1000.0,
                ),
                MetricSpec(
                    key="net.tcp.retransmits",
                    name="TCP retransmits",
                    unit="count",
                    direction="lower",
                    description="retransmitted segments reported by iperf3 for the upload direction",
                    weight=0.10,
                    scored=scored,
                    source="iperf3",
                    min_value=0.0,
                    max_value=100_000_000.0,
                ),
            ],
            metadata={"command": " ".join(upload_command), "direction": "upload"},
            duration_hint=f"iperf3 {streams} streams",
        )

        # Download and bidirectional are reported but not part of the base
        # throughput score; line-rate expectations differ by direction and
        # network policy.  They are still real measurements in the JSON.
        self._one_shot(ctx, result, duration, streams, "download", ["--reverse"])
        if ctx.config.iperf_bidir or ctx.config.profile == "deep":
            self._one_shot(ctx, result, duration, streams, "bidir", ["--bidir"])
        if ctx.config.iperf_udp and speed and ctx.config.network_scope == "lan":
            self._udp(ctx, result, sampler, duration, streams, speed)

        self._latency(ctx, result, host, port, scored)
        cpu_after = _cpu_snapshot(ctx.fs)
        busy = _cpu_busy_delta(cpu_before, cpu_after)
        if busy is not None:
            result.metadata["host_cpu_busy_pct_during_run"] = busy
        if not scored:
            result.warnings.append(
                "network scope is WAN: throughput/latency are reported but not scored, because "
                "WAN performance depends on the path rather than the server hardware"
            )
        result.status = "ok" if result.metrics else "invalid"
        return result

    def _one_shot(
        self,
        ctx: RunContext,
        result: BenchmarkResult,
        duration: float,
        streams: int,
        suffix: str,
        extra: list[str],
    ) -> None:
        seconds = min(duration, 5.0)
        command = self._base_command(ctx, seconds, streams, extra)
        outcome = ctx.runner.run(command, timeout=max(30.0, seconds * 4 + 20))
        if not outcome.ok:
            result.warnings.append(
                f"iperf3 {suffix} run failed: {outcome.error or outcome.stderr.strip()[-200:]}"
            )
            return
        try:
            payload = _parse_iperf_json(outcome.stdout)
        except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
            result.warnings.append(f"iperf3 {suffix} JSON parse failed: {exc}")
            return
        sent = _sum(payload, "sent")
        received = _sum(payload, "received")
        gbps = (_num(received, "bits_per_second") or _num(sent, "bits_per_second") or 0.0) / 1e9
        if suffix == "bidir":
            gbps = (
                (_num(sent, "bits_per_second") or 0.0) + (_num(received, "bits_per_second") or 0.0)
            ) / 1e9
        result.metrics.append(
            make_metric(
                key=f"net.tcp.{suffix}_gbps",
                name=f"TCP {suffix} aggregate",
                category="network",
                unit="Gbps",
                direction="higher",
                samples=[gbps],
                description=f"single iperf3 {suffix} run; informational",
                source="iperf3",
                scored=False,
                weight=0.0,
                metadata={"command": " ".join(command), "direction": suffix},
            )
        )

    def _udp(
        self,
        ctx: RunContext,
        result: BenchmarkResult,
        sampler: Sampler,
        duration: float,
        streams: int,
        speed_mbps: int,
    ) -> None:
        per_stream = max(1, int(speed_mbps * 0.85 / max(1, streams)))
        extra = ["--udp", "-b", f"{per_stream}M"]
        command = self._base_command(ctx, min(duration, 5.0), streams, extra)

        def udp(index: int) -> Mapping[str, float]:
            seconds = min(duration, 5.0) if index >= 0 else 1.0
            cmd = self._base_command(ctx, seconds, streams, extra)
            outcome = ctx.runner.run(cmd, timeout=max(30.0, seconds * 4 + 20))
            if not outcome.ok:
                raise RuntimeError(
                    outcome.error or outcome.stderr.strip()[-300:] or "iperf3 UDP failed"
                )
            payload = _parse_iperf_json(outcome.stdout)
            block = (
                payload.get("end", {}).get("sum") if isinstance(payload.get("end"), dict) else {}
            )
            if not isinstance(block, dict):
                block = _sum(payload, "received")
            return {
                "net.udp.gbps": (_num(block, "bits_per_second") or 0.0) / 1e9,
                "net.udp.loss_pct": _num(block, "lost_percent") or 0.0,
                "net.udp.jitter_ms": _num(block, "jitter_ms") or 0.0,
            }

        try:
            sampler.measure_multi(
                udp,
                [
                    MetricSpec(
                        key="net.udp.gbps",
                        name="UDP throughput",
                        unit="Gbps",
                        direction="higher",
                        description=f"iperf3 UDP at ~{per_stream * streams} Mbps requested",
                        weight=0.10,
                        source="iperf3",
                        min_value=0.001,
                        max_value=1000.0,
                    ),
                    MetricSpec(
                        key="net.udp.loss_pct",
                        name="UDP packet loss",
                        unit="%",
                        direction="lower",
                        description="packet loss under a saturating UDP stream",
                        weight=0.10,
                        source="iperf3",
                        min_value=0.0,
                        max_value=100.0,
                    ),
                    MetricSpec(
                        key="net.udp.jitter_ms",
                        name="UDP jitter",
                        unit="ms",
                        direction="lower",
                        description="iperf3 UDP jitter",
                        weight=0.10,
                        source="iperf3",
                        min_value=0.0,
                        max_value=100_000.0,
                    ),
                ],
                runs=min(3, ctx.runs),
                metadata={"command": " ".join(command), "requested_mbps": per_stream * streams},
            )
        except Exception as exc:
            result.warnings.append(f"UDP test skipped: {exc}")

    def _latency(
        self, ctx: RunContext, result: BenchmarkResult, host: str, port: int, scored: bool
    ) -> None:
        samples: list[float] = []
        for _ in range(12):
            started = time.perf_counter()
            try:
                with socket.create_connection((host, port), timeout=3):
                    pass
            except OSError:
                continue
            samples.append((time.perf_counter() - started) * 1000.0)
        if samples:
            # The first connect is a warm-up.
            measured = samples[1:] or samples
            result.metrics.append(
                make_metric(
                    key="net.tcp.rtt_ms",
                    name="TCP connect RTT",
                    category="network",
                    unit="ms",
                    direction="lower",
                    samples=measured,
                    description="TCP connect round-trip to the iperf3 endpoint; 11 probes after warm-up",
                    source="builtin",
                    weight=0.15,
                    scored=scored,
                    metadata={"server": host, "port": port, "method": "tcp-connect"},
                )
            )
            result.metrics.append(
                make_metric(
                    key="net.tcp.rtt_p95_ms",
                    name="TCP connect RTT p95",
                    category="network",
                    unit="ms",
                    direction="lower",
                    samples=[percentile(measured, 95)],
                    description="95th percentile TCP connect RTT",
                    source="builtin",
                    scored=False,
                    weight=0.0,
                    metadata={"method": "tcp-connect"},
                )
            )
        else:
            result.warnings.append("TCP RTT probes failed (endpoint closed or filtered)")

        ping = ctx.environment.tool("ping")
        if ping and ping.available and ping.path:
            command = [ping.path, "-c", "10", "-W", "2", host]
            outcome = ctx.runner.run(command, timeout=25)
            if outcome.ok:
                match = re.search(
                    r"=\s*([0-9.]+)/([0-9.]+)/([0-9.]+)/([0-9.]+)\s*ms", outcome.stdout
                )
                if match:
                    result.metrics.append(
                        make_metric(
                            key="net.ping.avg_ms",
                            name="ICMP ping average RTT",
                            category="network",
                            unit="ms",
                            direction="lower",
                            samples=[float(match.group(2))],
                            description="ping -c 10 average; informational (ICMP may be rate-limited)",
                            source="ping",
                            scored=False,
                            weight=0.0,
                            metadata={
                                "command": " ".join(command),
                                "min": float(match.group(1)),
                                "max": float(match.group(3)),
                            },
                        )
                    )
