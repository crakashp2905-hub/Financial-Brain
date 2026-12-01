"""Shared, reason-coded fail-closed gates for policy research candidates."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import StrEnum


class RejectionCode(StrEnum):
    INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"
    LEAKAGE_DETECTED = "LEAKAGE_DETECTED"
    STALE_DATA = "STALE_DATA"
    MISSING_RIGHTS = "MISSING_RIGHTS"
    EXCESSIVE_COST = "EXCESSIVE_COST"
    UNSAFE_ACTION = "UNSAFE_ACTION"


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ResearchGateError(ValueError):
    """Research gate input is malformed or outside its domain."""


@dataclass(frozen=True, slots=True)
class ResearchGateInputs:
    effective_sample_size: float
    minimum_sample_size: float
    leakage_detected: bool
    data_fresh: bool
    rights_allowed: bool | None
    expected_gross_edge_bps: float
    expected_cost_bps: float
    action_safe: bool
    evidence_sha256: str

    def __post_init__(self) -> None:
        numbers = (self.effective_sample_size, self.minimum_sample_size,
                   self.expected_gross_edge_bps, self.expected_cost_bps)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in numbers):
            raise ResearchGateError("gate metrics must be finite numbers")
        if self.effective_sample_size < 0 or self.minimum_sample_size <= 0:
            raise ResearchGateError("sample sizes must be nonnegative and minimum must be positive")
        if self.expected_cost_bps < 0:
            raise ResearchGateError("expected cost cannot be negative")
        for name in ("leakage_detected", "data_fresh", "action_safe"):
            if not isinstance(getattr(self, name), bool):
                raise ResearchGateError(f"{name} must be an explicit boolean")
        if self.rights_allowed not in (True, False, None):
            raise ResearchGateError("rights_allowed must be true, false, or unknown")
        if not isinstance(self.evidence_sha256, str) or not _SHA256.fullmatch(self.evidence_sha256):
            raise ResearchGateError("evidence_sha256 must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class ResearchGateResult:
    eligible: bool
    rejection_codes: tuple[RejectionCode, ...]
    evidence_sha256: str


def evaluate_research_gate(inputs: ResearchGateInputs) -> ResearchGateResult:
    """Reject a candidate for every failed gate; all reasons are deterministic and stable."""
    if not isinstance(inputs, ResearchGateInputs):
        raise ResearchGateError("typed ResearchGateInputs are required")
    codes: list[RejectionCode] = []
    if inputs.effective_sample_size < inputs.minimum_sample_size:
        codes.append(RejectionCode.INSUFFICIENT_SAMPLE)
    if inputs.leakage_detected:
        codes.append(RejectionCode.LEAKAGE_DETECTED)
    if not inputs.data_fresh:
        codes.append(RejectionCode.STALE_DATA)
    if inputs.rights_allowed is not True:
        codes.append(RejectionCode.MISSING_RIGHTS)
    if inputs.expected_gross_edge_bps <= inputs.expected_cost_bps:
        codes.append(RejectionCode.EXCESSIVE_COST)
    if not inputs.action_safe:
        codes.append(RejectionCode.UNSAFE_ACTION)
    result = tuple(codes)
    return ResearchGateResult(not result, result, inputs.evidence_sha256)
