"""Run configuration and benchmark profiles."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from svbench.errors import ConfigError
from svbench.models import CATEGORIES, Category

Profile = Literal["quick", "standard", "deep"]


@dataclass(frozen=True)
class ProfileSettings:
    name: Profile
    runs: int
    warmup: int
    duration_s: float
    cpu_duration_s: float
    mem_duration_s: float
    disk_duration_s: float
    net_duration_s: float
    system_duration_s: float
    max_workers: int
    storage_queue_depths: tuple[int, ...]
    storage_file_mib: int
    network_streams: int
    num_percentiles: bool


PROFILES: dict[Profile, ProfileSettings] = {
    "quick": ProfileSettings(
        name="quick",
        runs=2,
        warmup=1,
        duration_s=3.0,
        cpu_duration_s=1.0,
        mem_duration_s=1.0,
        disk_duration_s=2.0,
        net_duration_s=5.0,
        system_duration_s=1.0,
        max_workers=4,
        storage_queue_depths=(1, 16),
        storage_file_mib=256,
        network_streams=2,
        num_percentiles=False,
    ),
    "standard": ProfileSettings(
        name="standard",
        runs=5,
        warmup=1,
        duration_s=10.0,
        cpu_duration_s=3.0,
        mem_duration_s=2.0,
        disk_duration_s=4.0,
        net_duration_s=10.0,
        system_duration_s=2.0,
        max_workers=16,
        storage_queue_depths=(1, 4, 16, 32),
        storage_file_mib=1024,
        network_streams=4,
        num_percentiles=True,
    ),
    "deep": ProfileSettings(
        name="deep",
        runs=7,
        warmup=2,
        duration_s=20.0,
        cpu_duration_s=5.0,
        mem_duration_s=3.0,
        disk_duration_s=8.0,
        net_duration_s=20.0,
        system_duration_s=3.0,
        max_workers=32,
        storage_queue_depths=(1, 4, 16, 32, 64),
        storage_file_mib=4096,
        network_streams=8,
        num_percentiles=True,
    ),
}


@dataclass
class RunConfig:
    profile: Profile = "standard"
    only: set[Category] = field(default_factory=lambda: set(CATEGORIES))
    duration_s: float | None = None
    runs: int | None = None
    output: Literal["json", "html", "both", "none"] = "both"
    out_dir: str = "svbench-results"
    baseline_file: str | None = None
    baseline_min_confidence: float = 0.35
    destructive: bool = False
    confirmation: str | None = None
    force: bool = False
    resume: str | None = None
    dry_run: bool = False
    allow_write: bool = False
    disk_dir: str | None = None
    disk_device: str | None = None
    disk_test_file: str | None = None
    iperf_server: str | None = None
    iperf_port: int = 5201
    iperf_streams: int | None = None
    iperf_udp: bool = False
    iperf_bidir: bool = False
    network_scope: Literal["lan", "wan"] = "lan"
    redact: bool = False
    json_logs: bool = False
    tune: bool = True
    turbo: Literal["keep", "on", "off"] = "keep"
    pin: bool = True
    realtime: bool = False
    drop_caches: bool = False
    state_dir: str | None = None
    run_id: str | None = None
    quiet: bool = False
    verbose: bool = False
    root: str = "/"
    outlier_method: str = "iqr"
    seed: int = 0x5B3E
    keep_workdir: bool = False

    @property
    def settings(self) -> ProfileSettings:
        return PROFILES[self.profile]

    @property
    def effective_runs(self) -> int:
        return self.runs if self.runs is not None else self.settings.runs

    @property
    def effective_duration(self) -> float:
        return self.duration_s if self.duration_s is not None else self.settings.duration_s

    def category_duration(self, category: Category) -> float:
        if self.duration_s is not None:
            return self.duration_s
        settings = self.settings
        return {
            "cpu": settings.cpu_duration_s,
            "memory": settings.mem_duration_s,
            "storage": settings.disk_duration_s,
            "network": settings.net_duration_s,
            "system": settings.system_duration_s,
        }[category]

    def validate(self) -> None:
        if self.profile not in PROFILES:
            raise ConfigError(f"unknown profile {self.profile!r}")
        if not self.only:
            raise ConfigError("--only must select at least one category")
        unknown = set(self.only) - set(CATEGORIES)
        if unknown:
            raise ConfigError(f"unknown benchmark categories: {', '.join(sorted(unknown))}")
        runs = self.effective_runs
        if runs < 1 or runs > 50:
            raise ConfigError("--runs must be between 1 and 50")
        if self.duration_s is not None and not (0.2 <= self.duration_s <= 3600):
            raise ConfigError("--duration must be between 0.2 and 3600 seconds")
        if not 0.0 <= self.baseline_min_confidence <= 1.0:
            raise ConfigError("--baseline-min-confidence must be in [0, 1]")
        if self.iperf_port < 1 or self.iperf_port > 65535:
            raise ConfigError("--iperf-port must be in 1..65535")
        if self.destructive and self.confirmation != "DESTROY":
            raise ConfigError(
                "destructive tests require --confirm DESTROY (uppercase). "
                "No destructive read/write test will start without it."
            )
        if self.destructive and not self.disk_device:
            raise ConfigError(
                "--destructive is only supported with --disk-device (an unmounted raw block device); "
                "svbench never overwrites a regular test file"
            )
        if self.disk_device and not self.disk_device.startswith("/dev/"):
            raise ConfigError("--disk-device must be an absolute /dev/... path")
        if self.iperf_server:
            host = (
                self.iperf_server.rsplit(":", 1)[0]
                if self.iperf_server.count(":") == 1
                else self.iperf_server
            )
            if not host or host.startswith("-") or " " in host:
                raise ConfigError("invalid --iperf-server value")
        if self.output == "none" and not self.quiet:
            # Still useful for a score-only run; logging explains the choice.
            pass
