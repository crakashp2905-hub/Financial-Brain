"""Offline-RL research/shadow eligibility gate; never a live-execution grant."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from enum import StrEnum

_SHA = re.compile(r"^[0-9a-f]{64}$")


class OfflineRLGateError(ValueError):
    """Invalid offline-RL policy or evaluation-gate evidence."""


class OfflineRLStage(StrEnum):
    RESEARCH_ONLY = "RESEARCH_ONLY"
    SHADOW_ONLY = "SHADOW_ONLY"
    HUMAN_REVIEW_REQUIRED = "HUMAN_REVIEW_REQUIRED"


@dataclass(frozen=True, slots=True)
class OfflineRLGateEvidence:
    policy_sha256: str
    oos_report_sha256: str | None = None
    oos_independent: bool = False
    oos_passed: bool = False
    forward_report_sha256: str | None = None
    forward_prospective: bool = False
    forward_passed: bool = False
    costs_reconciled: bool = False
    human_approval_sha256: str | None = None
    risk_report_sha256: str | None = None
    cvar_loss_fraction: float | None = None
    cvar_uncertainty_fraction: float | None = None
    risk_budget_fraction: float | None = None
    worst_episode_loss_fraction: float | None = None
    maximum_episode_loss_fraction: float | None = None

    def __post_init__(self) -> None:
        for name in ("policy_sha256", "oos_report_sha256", "forward_report_sha256",
                     "human_approval_sha256", "risk_report_sha256"):
            value = getattr(self, name)
            if value is not None and _SHA.fullmatch(value) is None:
                raise OfflineRLGateError(f"{name} must be a lowercase SHA-256")
        flags = ("oos_independent", "oos_passed", "forward_prospective", "forward_passed", "costs_reconciled")
        if any(type(getattr(self, flag)) is not bool for flag in flags):
            raise OfflineRLGateError("gate flags must be boolean")
        if self.oos_passed and (self.oos_report_sha256 is None or not self.oos_independent):
            raise OfflineRLGateError("passing OOS requires an independent report receipt")
        if self.forward_passed and (self.forward_report_sha256 is None or not self.forward_prospective
                                    or not self.costs_reconciled):
            raise OfflineRLGateError("passing forward gate requires prospective, cost-reconciled evidence")
        risk_fields = (self.cvar_loss_fraction, self.cvar_uncertainty_fraction, self.risk_budget_fraction,
                       self.worst_episode_loss_fraction, self.maximum_episode_loss_fraction)
        if any(value is not None for value in risk_fields):
            if self.risk_report_sha256 is None or any(value is None for value in risk_fields):
                raise OfflineRLGateError("tail-risk gate requires a hashed report and all budget metrics")
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   or not math.isfinite(value) or not 0 <= value <= 1 for value in risk_fields):
                raise OfflineRLGateError("tail-risk and loss-budget metrics must be finite fractions in [0, 1]")


@dataclass(frozen=True, slots=True)
class OfflineRLGateReport:
    policy_sha256: str
    stage: OfflineRLStage
    reasons: tuple[str, ...]
    oos_evidence_sha256: str | None
    forward_evidence_sha256: str | None
    human_approval_sha256: str | None
    live_execution_allowed: bool
    report_sha256: str


def evaluate_offline_rl_gate(evidence: OfflineRLGateEvidence) -> OfflineRLGateReport:
    """Require independent OOS, then prospective net economics, then human approval.

    Passing every stage reaches HUMAN_REVIEW_REQUIRED only; broker or live-capital
    authorization is intentionally outside this interface.
    """
    if not isinstance(evidence, OfflineRLGateEvidence):
        raise OfflineRLGateError("typed frozen offline-RL gate evidence is required")
    reasons: list[str] = []
    if evidence.risk_report_sha256 is None:
        reasons.append("TAIL_RISK_BUDGET_EVIDENCE_MISSING")
    elif (evidence.cvar_loss_fraction is None or evidence.cvar_uncertainty_fraction is None
          or evidence.risk_budget_fraction is None
          or evidence.worst_episode_loss_fraction is None
          or evidence.maximum_episode_loss_fraction is None):
        reasons.append("TAIL_RISK_BUDGET_EVIDENCE_INCOMPLETE")
    elif evidence.cvar_loss_fraction + evidence.cvar_uncertainty_fraction > evidence.risk_budget_fraction:
        reasons.append("UPPER_CVAR_EXCEEDS_RISK_BUDGET")
    elif evidence.worst_episode_loss_fraction > evidence.maximum_episode_loss_fraction:
        reasons.append("CATASTROPHIC_EPISODE_LOSS_EXCEEDS_CAP")
    if not evidence.oos_independent or not evidence.oos_report_sha256:
        reasons.append("INDEPENDENT_OOS_EVIDENCE_MISSING")
    elif not evidence.oos_passed:
        reasons.append("INDEPENDENT_OOS_GATE_FAILED")
    if reasons:
        stage = OfflineRLStage.RESEARCH_ONLY
    elif not evidence.forward_prospective or not evidence.forward_report_sha256:
        reasons.append("PROSPECTIVE_FORWARD_EVIDENCE_MISSING")
        stage = OfflineRLStage.SHADOW_ONLY
    elif not evidence.costs_reconciled:
        reasons.append("FORWARD_COST_RECONCILIATION_MISSING")
        stage = OfflineRLStage.SHADOW_ONLY
    elif not evidence.forward_passed:
        reasons.append("FORWARD_ECONOMIC_GATE_FAILED")
        stage = OfflineRLStage.SHADOW_ONLY
    elif evidence.human_approval_sha256 is None:
        reasons.append("HUMAN_APPROVAL_REQUIRED")
        stage = OfflineRLStage.HUMAN_REVIEW_REQUIRED
    else:
        stage = OfflineRLStage.HUMAN_REVIEW_REQUIRED
        reasons.append("HUMAN_APPROVAL_RECORDED_LIVE_AUTHORIZATION_STILL_EXTERNAL")
    body = {
        "schema": "fb.learning.offline_rl_gate.v1", "policy_sha256": evidence.policy_sha256,
        "stage": stage.value, "reasons": reasons,
        "oos_report_sha256": evidence.oos_report_sha256,
        "forward_report_sha256": evidence.forward_report_sha256,
        "human_approval_sha256": evidence.human_approval_sha256,
        "risk_report_sha256": evidence.risk_report_sha256,
        "cvar_loss_fraction": evidence.cvar_loss_fraction,
        "cvar_uncertainty_fraction": evidence.cvar_uncertainty_fraction,
        "risk_budget_fraction": evidence.risk_budget_fraction,
        "worst_episode_loss_fraction": evidence.worst_episode_loss_fraction,
        "maximum_episode_loss_fraction": evidence.maximum_episode_loss_fraction,
        "live_execution_allowed": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()
    return OfflineRLGateReport(evidence.policy_sha256, stage, tuple(reasons),
                               evidence.oos_report_sha256, evidence.forward_report_sha256,
                               evidence.human_approval_sha256, False, digest)


__all__ = ["OfflineRLGateError", "OfflineRLGateEvidence", "OfflineRLGateReport",
           "OfflineRLStage", "evaluate_offline_rl_gate"]
