"""Reproducible experiment reports with separate economic and engineering evidence."""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Literal

from .contracts import EvidenceRef

ExperimentVerdict = Literal["PASS", "FAIL", "INCONCLUSIVE", "BLOCKED"]


class ExperimentReportError(ValueError):
    """An experiment report is incomplete, inconsistent, or not point-in-time safe."""


@dataclass(frozen=True, slots=True)
class ValidationEvidence:
    check_id: str
    passed: bool
    evidence: EvidenceRef

    def __post_init__(self) -> None:
        if not isinstance(self.check_id, str) or not self.check_id.strip():
            raise ExperimentReportError("validation check_id is required")
        if not isinstance(self.passed, bool):
            raise ExperimentReportError("validation result must be an explicit boolean")
        if not isinstance(self.evidence, EvidenceRef):
            raise ExperimentReportError("validation evidence must be a typed EvidenceRef")


@dataclass(frozen=True, slots=True)
class ExperimentReport:
    experiment_id: str
    trial_id: str
    family_id: str
    instrument_universe: tuple[str, ...]
    horizon: str
    verdict: ExperimentVerdict
    gross_expected_edge_bps: float
    expected_cost_bps: float
    net_expected_edge_bps: float
    uncertainty_bps: float
    capacity_inr: float
    risk_budget_inr: float
    effective_sample_size: float
    rationale: str
    limitations: tuple[str, ...]
    provenance: tuple[EvidenceRef, ...]
    validation_evidence: tuple[ValidationEvidence, ...]
    available_at_utc: datetime

    def __post_init__(self) -> None:
        for name in ("experiment_id", "trial_id", "family_id", "horizon"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or value.strip() != value:
                raise ExperimentReportError(f"{name} is required")
        if self.verdict not in {"PASS", "FAIL", "INCONCLUSIVE", "BLOCKED"}:
            raise ExperimentReportError("unsupported experiment verdict")
        if (not isinstance(self.instrument_universe, tuple) or not self.instrument_universe
                or any(not isinstance(item, str) or not item.strip() for item in self.instrument_universe)):
            raise ExperimentReportError("instrument universe must be a nonempty tuple")
        object.__setattr__(self, "instrument_universe", tuple(sorted(set(self.instrument_universe))))
        values = (self.gross_expected_edge_bps, self.expected_cost_bps, self.net_expected_edge_bps,
                  self.uncertainty_bps, self.capacity_inr, self.risk_budget_inr, self.effective_sample_size)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in values):
            raise ExperimentReportError("economic and sample metrics must be finite numbers")
        if self.expected_cost_bps < 0 or self.uncertainty_bps < 0 or self.capacity_inr < 0 or \
                self.risk_budget_inr < 0 or self.effective_sample_size < 0:
            raise ExperimentReportError("cost, uncertainty, capacity, risk budget, and sample size cannot be negative")
        if not math.isclose(self.net_expected_edge_bps,
                            self.gross_expected_edge_bps - self.expected_cost_bps,
                            rel_tol=0.0, abs_tol=1e-8):
            raise ExperimentReportError("net expected edge must equal gross edge minus expected cost")
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ExperimentReportError("human-readable economic rationale is required")
        if (not isinstance(self.limitations, tuple)
                or any(not isinstance(item, str) or not item.strip() for item in self.limitations)):
            raise ExperimentReportError("limitations must be a tuple of nonempty statements")
        if (not isinstance(self.provenance, tuple) or not self.provenance
                or any(not isinstance(item, EvidenceRef) for item in self.provenance)):
            raise ExperimentReportError("at least one typed experiment provenance reference is required")
        if (not isinstance(self.validation_evidence, tuple)
                or any(not isinstance(item, ValidationEvidence) for item in self.validation_evidence)):
            raise ExperimentReportError("validation evidence must be typed")
        if not isinstance(self.available_at_utc, datetime) or self.available_at_utc.tzinfo is None \
                or self.available_at_utc.utcoffset() is None:
            raise ExperimentReportError("available_at_utc must be timezone-aware")
        available = self.available_at_utc
        if any(ref.available_at_utc > available for ref in self.provenance) or any(
                check.evidence.available_at_utc > available for check in self.validation_evidence):
            raise ExperimentReportError("report availability predates linked evidence")
        object.__setattr__(self, "available_at_utc", available.astimezone(timezone.utc))

    @staticmethod
    def _evidence_record(ref: EvidenceRef) -> dict[str, str]:
        return {"evidence_id": ref.evidence_id, "sha256": ref.sha256,
                "available_at_utc": ref.available_at_utc.isoformat(), "source_id": ref.source_id}

    def machine_record(self) -> dict[str, object]:
        """Return stable JSON-compatible fields; test counts are intentionally not outcome metrics."""
        body = asdict(self)
        body["schema"] = "fb.experiment-report.v1"
        body["instrument_universe"] = list(self.instrument_universe)
        body["limitations"] = list(self.limitations)
        body["provenance"] = [self._evidence_record(ref) for ref in self.provenance]
        body["validation_evidence"] = [
            {"check_id": item.check_id, "passed": item.passed,
             "evidence": self._evidence_record(item.evidence)}
            for item in self.validation_evidence
        ]
        body["available_at_utc"] = self.available_at_utc.isoformat()
        return body

    def to_json(self) -> str:
        return json.dumps(self.machine_record(), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)

    def render_rationale(self) -> str:
        """Render economic outcome and validation evidence in explicitly separate sections."""
        checks = ", ".join(
            f"{item.check_id}={'PASS' if item.passed else 'FAIL'}" for item in self.validation_evidence
        ) or "No engineering validation evidence supplied"
        limits = "; ".join(self.limitations) or "None stated"
        return (
            f"## Experiment {self.experiment_id}: {self.verdict}\n\n"
            f"**Economic rationale:** {self.rationale}\n\n"
            f"Gross expected edge: {self.gross_expected_edge_bps:.2f} bps; expected costs: "
            f"{self.expected_cost_bps:.2f} bps; net expected edge: {self.net_expected_edge_bps:.2f} bps. "
            f"Uncertainty: {self.uncertainty_bps:.2f} bps. Effective sample size: "
            f"{self.effective_sample_size:.1f}. Capacity: ₹{self.capacity_inr:,.0f}; "
            f"risk budget: ₹{self.risk_budget_inr:,.0f}.\n\n"
            f"**Engineering validation (not performance evidence):** {checks}.\n\n"
            f"**Limitations:** {limits}\n\n"
            f"Available at: {self.available_at_utc.isoformat()}"
        )
