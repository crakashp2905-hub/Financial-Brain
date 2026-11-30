"""Research-only uncertainty abstention and stress-budgeted fractional sizing."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

from .q_uncertainty import QUncertaintyReport
from .stress_scenarios import StressScenarioFamily


class UncertaintySizingError(ValueError):
    """Invalid uncertainty interval, cost, or risk-budget input."""


@dataclass(frozen=True, slots=True)
class UncertaintySizingEvidence:
    bootstrap_lower_return: float
    bootstrap_upper_return: float
    stress_lower_return: float
    transaction_cost_fraction: float
    remaining_risk_budget_fraction: float
    maximum_allocation_fraction: float
    minimum_net_edge_fraction: float = 0.0


@dataclass(frozen=True, slots=True)
class UncertaintySizingDecision:
    abstain: bool
    allocation_fraction: float
    bootstrap_net_lower_bound: float
    stress_net_lower_bound: float
    stress_loss_per_unit_fraction: float
    rejection_reasons: tuple[str, ...]
    decision_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


@dataclass(frozen=True, slots=True)
class PolicyStressOutcome:
    scenario_id: str
    scenario_sha256: str
    gross_return: float
    costs_reconciled: bool
    horizon_sessions: int


@dataclass(frozen=True, slots=True)
class UncertaintySizingStudyReport:
    state: str
    action: str
    bootstrap_report_sha256: str
    stress_family_sha256: str
    stress_lower_return: float | None
    scenarios_covered: int
    abstain: bool
    allocation_fraction: float
    rejection_reasons: tuple[str, ...]
    decision: UncertaintySizingDecision | None
    report_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def _valid_stress_family(family: StressScenarioFamily) -> bool:
    scenario_hashes: list[str] = []
    for scenario in family.scenarios:
        body = {
            "schema": "fb.learning.stress_scenario.v1",
            "scenario_id": scenario.scenario_id, "version": scenario.version,
            "kind": scenario.kind, "historical_block_id": scenario.historical_block_id,
            "source_sha256": scenario.source_sha256, "block_sha256": scenario.block_sha256,
            "returns": scenario.returns, "margin_fractions": scenario.margin_fractions,
            "perturbation": scenario.perturbation, "synthetic": scenario.synthetic,
        }
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                  allow_nan=False).encode()).hexdigest()
        if digest != scenario.scenario_sha256:
            return False
        scenario_hashes.append(digest)
    family_body = {"schema": "fb.learning.stress_scenario_family.v1",
                   "version": family.version, "scenarios": scenario_hashes}
    digest = hashlib.sha256(json.dumps(family_body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return digest == family.family_sha256


def decide_uncertainty_aware_size(evidence: UncertaintySizingEvidence) -> UncertaintySizingDecision:
    """Abstain unless bootstrap net LCB clears hurdle; size to stress loss budget."""
    if not isinstance(evidence, UncertaintySizingEvidence):
        raise UncertaintySizingError("typed uncertainty-sizing evidence is required")
    values = (evidence.bootstrap_lower_return, evidence.bootstrap_upper_return,
              evidence.stress_lower_return, evidence.transaction_cost_fraction,
              evidence.remaining_risk_budget_fraction, evidence.maximum_allocation_fraction,
              evidence.minimum_net_edge_fraction)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in values):
        raise UncertaintySizingError("all return, cost and sizing inputs must be finite numbers")
    if evidence.bootstrap_lower_return > evidence.bootstrap_upper_return:
        raise UncertaintySizingError("bootstrap interval must be ordered")
    if (evidence.transaction_cost_fraction < 0 or evidence.remaining_risk_budget_fraction < 0
            or not 0 < evidence.maximum_allocation_fraction <= 1
            or evidence.minimum_net_edge_fraction < 0):
        raise UncertaintySizingError("cost/hurdle must be nonnegative and size/budget within valid bounds")
    bootstrap_net_lcb = evidence.bootstrap_lower_return - evidence.transaction_cost_fraction
    stress_net_lcb = evidence.stress_lower_return - evidence.transaction_cost_fraction
    stress_loss = max(0.0, -stress_net_lcb)
    reasons: list[str] = []
    if bootstrap_net_lcb <= evidence.minimum_net_edge_fraction:
        reasons.append("BOOTSTRAP_NET_LOWER_BOUND_BELOW_HURDLE")
    if evidence.remaining_risk_budget_fraction <= 0:
        reasons.append("NO_REMAINING_RISK_BUDGET")
    if reasons:
        allocation = 0.0
    elif stress_loss > 0:
        allocation = min(evidence.maximum_allocation_fraction,
                         evidence.remaining_risk_budget_fraction / stress_loss)
    else:
        allocation = evidence.maximum_allocation_fraction
    body = {"schema": "fb.learning.uncertainty_sizing.v1",
            "evidence": {name: getattr(evidence, name) for name in evidence.__dataclass_fields__},
            "bootstrap_net_lcb": bootstrap_net_lcb, "stress_net_lcb": stress_net_lcb,
            "stress_loss_per_unit_fraction": stress_loss, "allocation_fraction": allocation,
            "abstain": bool(reasons), "rejection_reasons": reasons,
            "research_only": True, "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return UncertaintySizingDecision(bool(reasons), allocation, bootstrap_net_lcb,
                                     stress_net_lcb, stress_loss, tuple(reasons), digest)


def study_uncertainty_aware_policy_size(
    *, bootstrap_report: QUncertaintyReport,
    stress_family: StressScenarioFamily,
    stress_outcomes: tuple[PolicyStressOutcome, ...],
    state: str,
    action: str,
    transaction_cost_fraction: float,
    remaining_risk_budget_fraction: float,
    maximum_allocation_fraction: float,
    minimum_net_edge_fraction: float = 0.0,
) -> UncertaintySizingStudyReport:
    """Join episode-bootstrap Q bounds and full stress outcomes into a size study.

    Every scenario in the frozen family must have one matching strategy outcome, and
    every scenario cost must be reconciled. Missing bootstrap support or an ineligible
    lower bound yields an explicit zero-size abstention, never an optimistic fallback.
    """
    from .q_uncertainty import verify_q_uncertainty_report

    if not isinstance(bootstrap_report, QUncertaintyReport) or not verify_q_uncertainty_report(bootstrap_report):
        raise UncertaintySizingError("typed episode-bootstrap uncertainty report is required")
    if (not isinstance(stress_family, StressScenarioFamily) or not stress_family.scenarios
            or not _valid_stress_family(stress_family)):
        raise UncertaintySizingError("typed nonempty stress scenario family is required")
    scenario_horizons = {len(scenario.returns) for scenario in stress_family.scenarios}
    if scenario_horizons != {bootstrap_report.horizon_sessions}:
        raise UncertaintySizingError(
            "bootstrap and stress scenario return horizons must match exactly"
        )
    if not isinstance(state, str) or not state.strip() or not isinstance(action, str) or not action.strip():
        raise UncertaintySizingError("state and action identity are required")
    sizing_inputs = (transaction_cost_fraction, remaining_risk_budget_fraction,
                     maximum_allocation_fraction, minimum_net_edge_fraction)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in sizing_inputs):
        raise UncertaintySizingError("cost, risk budget, size cap and edge hurdle must be finite")
    if (transaction_cost_fraction < 0 or remaining_risk_budget_fraction < 0
            or not 0 < maximum_allocation_fraction <= 1 or minimum_net_edge_fraction < 0):
        raise UncertaintySizingError("cost/hurdle must be nonnegative and size/budget within valid bounds")
    if not isinstance(stress_outcomes, tuple) or any(
        not isinstance(row, PolicyStressOutcome) for row in stress_outcomes
    ):
        raise UncertaintySizingError("typed immutable stress outcome tuple is required")
    expected = {row.scenario_id: row for row in stress_family.scenarios}
    actual = {row.scenario_id: row for row in stress_outcomes}
    if len(actual) != len(stress_outcomes) or set(actual) != set(expected):
        raise UncertaintySizingError("stress outcomes must cover each family scenario exactly once")
    for scenario_id, outcome in actual.items():
        scenario = expected[scenario_id]
        if (outcome.scenario_sha256 != scenario.scenario_sha256
                or isinstance(outcome.gross_return, bool)
                or not isinstance(outcome.gross_return, (int, float))
                or not math.isfinite(outcome.gross_return)
                or type(outcome.horizon_sessions) is not int
                or outcome.horizon_sessions != bootstrap_report.horizon_sessions
                or type(outcome.costs_reconciled) is not bool):
            raise UncertaintySizingError("stress outcome scenario hash or financial fields are invalid")
    stress_lower = min(float(row.gross_return) for row in stress_outcomes)
    estimate = bootstrap_report.estimates.get((state, action))
    reasons: list[str] = []
    if estimate is None:
        reasons.append("BOOTSTRAP_STATE_ACTION_UNAVAILABLE")
    elif (estimate.lower_bound is None or estimate.upper_bound is None
          or not estimate.costs_reconciled or not estimate.action_supported
          or estimate.independent_episode_count < bootstrap_report.minimum_independent_episodes):
        reasons.append("BOOTSTRAP_INTERVAL_OR_COST_EVIDENCE_UNAVAILABLE")
    if not all(row.costs_reconciled for row in stress_outcomes):
        reasons.append("STRESS_COST_RECONCILIATION_INCOMPLETE")
    decision: UncertaintySizingDecision | None = None
    if not reasons:
        assert estimate is not None and estimate.lower_bound is not None and estimate.upper_bound is not None
        decision = decide_uncertainty_aware_size(UncertaintySizingEvidence(
            bootstrap_lower_return=estimate.lower_bound,
            bootstrap_upper_return=estimate.upper_bound,
            stress_lower_return=stress_lower,
            transaction_cost_fraction=transaction_cost_fraction,
            remaining_risk_budget_fraction=remaining_risk_budget_fraction,
            maximum_allocation_fraction=maximum_allocation_fraction,
            minimum_net_edge_fraction=minimum_net_edge_fraction,
        ))
        reasons.extend(decision.rejection_reasons)
    abstain = bool(reasons) or (decision.abstain if decision else True)
    allocation = 0.0 if reasons else (decision.allocation_fraction if decision else 0.0)
    body = {
        "schema": "fb.learning.uncertainty_sizing_study.v1",
        "state": state, "action": action,
        "bootstrap_report_sha256": bootstrap_report.report_sha256,
        "stress_family_sha256": stress_family.family_sha256,
        "stress_outcomes": [[row.scenario_id, row.scenario_sha256, row.gross_return,
                             row.costs_reconciled, row.horizon_sessions]
                            for row in sorted(stress_outcomes,
                                                                     key=lambda item: item.scenario_id)],
        "transaction_cost_fraction": transaction_cost_fraction,
        "remaining_risk_budget_fraction": remaining_risk_budget_fraction,
        "maximum_allocation_fraction": maximum_allocation_fraction,
        "minimum_net_edge_fraction": minimum_net_edge_fraction,
        "stress_lower_return": stress_lower,
        "decision_sha256": None if decision is None else decision.decision_sha256,
        "abstain": abstain,
        "allocation_fraction": allocation,
        "rejection_reasons": reasons,
        "promotion_authorized": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return UncertaintySizingStudyReport(
        state, action, bootstrap_report.report_sha256, stress_family.family_sha256,
        stress_lower, len(stress_outcomes), abstain, allocation,
        tuple(reasons), decision, digest,
    )


__all__ = ["PolicyStressOutcome", "UncertaintySizingDecision", "UncertaintySizingError",
           "UncertaintySizingEvidence", "UncertaintySizingStudyReport",
           "decide_uncertainty_aware_size", "study_uncertainty_aware_policy_size"]
