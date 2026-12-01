"""Cooperative runtime resource budgets for isolated research campaigns."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from pathlib import Path


class RuntimeBudgetError(RuntimeError):
    """Research must stop because a configured resource limit is exhausted."""


@dataclass(frozen=True, slots=True)
class ResearchRuntimeLimits:
    cpu_seconds: float
    gpu_seconds: float
    wall_seconds: float
    disk_bytes: int
    trial_count: int

    def __post_init__(self) -> None:
        for name in ("cpu_seconds", "gpu_seconds", "wall_seconds"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        for name in ("disk_bytes", "trial_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


class ResearchRuntimeBudget:
    """Cooperative fail-closed monitor; call `check` at each executor safe point."""

    def __init__(self, limits: ResearchRuntimeLimits, scratch_directory: Path) -> None:
        if not isinstance(limits, ResearchRuntimeLimits):
            raise ValueError("typed ResearchRuntimeLimits are required")
        self.limits = limits
        self.scratch_directory = Path(scratch_directory).resolve()
        if not self.scratch_directory.is_dir():
            raise ValueError("scratch_directory must exist and be a directory")
        self._cpu_start = time.process_time()
        self._wall_start = time.monotonic()
        self._gpu_seconds = 0.0
        self._trials = 0
        self._halt_reason: str | None = None

    @property
    def trials_started(self) -> int:
        return self._trials

    @property
    def halted(self) -> bool:
        return self._halt_reason is not None

    @property
    def halt_reason(self) -> str | None:
        return self._halt_reason

    def report_gpu_seconds(self, seconds: float) -> None:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError("GPU seconds must be finite and nonnegative")
        self._gpu_seconds += float(seconds)
        self.check()

    def start_trial(self) -> None:
        self.check()
        if self._trials >= self.limits.trial_count:
            self._halt("TRIAL_BUDGET_EXHAUSTED")
        self._trials += 1
        self.check()

    def check(self) -> None:
        if self._halt_reason is not None:
            raise RuntimeBudgetError(self._halt_reason)
        if time.process_time() - self._cpu_start >= self.limits.cpu_seconds:
            self._halt("CPU_BUDGET_EXHAUSTED")
        if time.monotonic() - self._wall_start >= self.limits.wall_seconds:
            self._halt("WALL_TIME_BUDGET_EXHAUSTED")
        if self._gpu_seconds >= self.limits.gpu_seconds:
            self._halt("GPU_BUDGET_EXHAUSTED")
        if self._disk_usage() > self.limits.disk_bytes:
            self._halt("SCRATCH_DISK_BUDGET_EXHAUSTED")

    def _disk_usage(self) -> int:
        total = 0
        for path in self.scratch_directory.rglob("*"):
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        return total

    def _halt(self, reason: str) -> None:
        self._halt_reason = reason
        raise RuntimeBudgetError(reason)
