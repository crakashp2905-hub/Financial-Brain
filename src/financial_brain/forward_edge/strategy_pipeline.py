"""Versioned candidate-to-paper execution pipeline (FB-0801).

This adapter joins an approved strategy candidate to the existing durable
forward-session decision, risk, manifest, OMS, fill, and account projections.
It is paper-only and never routes to a broker.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from financial_brain.forward_edge.strategy_adapter import (
    CandidateSignal,
    CanonicalIntent,
    StrategyAdapterError,
    adapt_candidate,
)
from financial_brain.learning.risk_model_guard import RiskModelEvidence, evaluate_risk_model_guard
from financial_brain.kernel.registry import StrategyEligibility, StrategySpec
from financial_brain.forward_edge.index_option_monitor import IndexOptionMonitorError, OptionExitPolicy

if TYPE_CHECKING:
    from financial_brain.forward_edge.session_runner import ForwardSessionRunner


class StrategyPipelineError(ValueError):
    """A candidate cannot safely traverse the canonical paper pipeline."""


@dataclass(frozen=True)
class CandidateExecution:
    intent: CanonicalIntent
    receipt: dict[str, Any] | None


def execute_candidate(
    runner: ForwardSessionRunner,
    *,
    session_id: str,
    spec: StrategySpec,
    eligibility: StrategyEligibility,
    signal: CandidateSignal,
    input_event_ids: tuple[str, ...],
    manifest: dict[str, Any],
    risk: dict[str, Any],
    execution: dict[str, Any],
) -> CandidateExecution:
    """Record a frozen candidate through the canonical paper OMS lifecycle.

    ``execution`` contains only the existing runner's market/execution controls
    (quote event, limit, tick, latency, and fill constraints). Identity fields
    are derived from the canonical candidate and cannot be overridden.

    Each step is persisted by the runner's idempotent journal/outbox. Calling
    this function again after a process restart reuses the same decision and
    order identities; conflicting retries fail closed in the underlying store.
    A risk rejection is recorded as WITHHELD and cannot reach the OMS.
    """
    if (
        eligibility.strategy_id != spec.strategy_id
        or eligibility.version != spec.version
        or eligibility.spec_sha256 != spec.hash()
        or eligibility.status not in {"PAPER_ELIGIBLE", "FROZEN_CHALLENGER", "VERIFIED"}
    ):
        raise StrategyPipelineError("candidate requires matching frozen paper eligibility")
    try:
        config = runner.state_store.config(session_id)
    except (AttributeError, KeyError, ValueError) as exc:
        raise StrategyPipelineError("candidate session has no readable frozen strategy eligibility") from exc
    frozen_rows = config.constraints.get("strategy_eligibilities", [])
    if not isinstance(frozen_rows, list):
        raise StrategyPipelineError("session strategy eligibility must be a frozen list")
    matching_rows = [
        row for row in frozen_rows
        if isinstance(row, dict)
        and row.get("strategy_id") == spec.strategy_id
        and row.get("version") == spec.version
    ]
    if matching_rows != [asdict(eligibility)]:
        raise StrategyPipelineError("candidate eligibility does not match the session's frozen eligibility")
    try:
        intent = adapt_candidate(signal, spec)
    except StrategyAdapterError as exc:
        raise StrategyPipelineError(str(exc)) from exc

    try:
        decided_at = datetime.fromisoformat(signal.decision_time_utc.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StrategyPipelineError("candidate decision time must be ISO-8601") from exc
    if decided_at.tzinfo is None or decided_at.utcoffset() is None:
        raise StrategyPipelineError("candidate decision time must include a timezone")
    if not input_event_ids:
        raise StrategyPipelineError("candidate must cite at least one input market event")
    selected = next(
        (row for row in manifest.get("selections", [])
         if isinstance(row, dict) and row.get("symbol") == signal.symbol),
        None,
    )
    if selected is None or signal.quantity > selected.get("quantity", 0):
        raise StrategyPipelineError("candidate must match a funded manifest selection")
    if manifest.get("decision_id") != signal.decision_id:
        raise StrategyPipelineError("manifest decision identity differs from the candidate")
    policy_feature_ids = signal.signal_payload.get("feature_ids")
    policy_feature_schema = signal.signal_payload.get("feature_schema_sha256")
    if (not isinstance(policy_feature_ids, list) or not policy_feature_ids
            or any(not isinstance(value, str) for value in policy_feature_ids)
            or len(set(policy_feature_ids)) != len(policy_feature_ids)
            or sorted(policy_feature_ids) != manifest.get("feature_ids")
            or policy_feature_schema != manifest.get("feature_schema_sha256")):
        raise StrategyPipelineError(
            "candidate policy feature IDs and schema hash must match its decision manifest"
        )
    allowed = risk.get("allowed")
    if type(allowed) is not bool:
        raise StrategyPipelineError("risk verdict must contain an explicit boolean")
    reason_codes = tuple(str(code) for code in risk.get("reason_codes", ()))
    risk_model_evidence = risk.get("risk_model_evidence")
    if allowed and not isinstance(risk_model_evidence, RiskModelEvidence):
        raise StrategyPipelineError("allowed candidate requires typed portfolio risk-model evidence")
    if isinstance(risk_model_evidence, RiskModelEvidence):
        guard = evaluate_risk_model_guard(risk_model_evidence)
        bindings = (
            ("expected_tail_loss_fraction", risk_model_evidence.estimated_tail_loss_fraction),
            ("tail_loss_uncertainty_fraction",
             risk_model_evidence.estimated_tail_loss_uncertainty_fraction),
            ("risk_budget_fraction", risk_model_evidence.risk_budget_fraction),
        )
        if (manifest.get("tail_risk_evidence_sha256") != guard.evidence_sha256
                or any(Decimal(str(manifest.get(key, "NaN"))) != Decimal(str(value))
                       for key, value in bindings)):
            raise StrategyPipelineError("decision manifest does not bind the candidate's evaluated tail-risk evidence")
        if allowed and not guard.permitted_for_research_paper:
            allowed = False
            reason_codes = tuple(sorted({*reason_codes, "RISK_MODEL_GUARD_BLOCKED", *guard.reasons}))
    if not allowed and not reason_codes:
        raise StrategyPipelineError("risk rejection requires at least one reason code")
    if allowed:
        required_execution_fields = {
            "event_id", "limit_price", "tick_size", "freeze_limit", "slice_size",
            "adverse_slippage_bps", "latency_ms",
        }
        if required_execution_fields - execution.keys():
            missing = ", ".join(sorted(required_execution_fields - execution.keys()))
            raise StrategyPipelineError(f"execution controls are missing: {missing}")
        if {"session_id", "order_id", "decision_id", "side", "quantity", "quantity_unit"} & execution.keys():
            raise StrategyPipelineError("execution cannot override canonical candidate identity")
        if Decimal(str(execution["limit_price"])) != signal.reference_price:
            raise StrategyPipelineError("paper limit must match the candidate's frozen reference price")

    decision_payload = {
        "candidate_intent": intent.as_dict(),
        "feature_ids": sorted(policy_feature_ids),
        "feature_schema_sha256": policy_feature_schema,
        "eligibility": {
            "status": eligibility.status,
            "source_ref": eligibility.source_ref,
            "source_sha256": eligibility.source_sha256,
            "spec_sha256": eligibility.spec_sha256,
        },
    }
    # Preserve stable issue identity in the decision journal so dashboards and lifecycle
    # reconciliation can follow one issued forecast through risk, OMS and close receipts.
    forecast_binding = {
        "forecast_id": signal.signal_payload.get("forecast_id"),
        "forecast_payload_sha256": signal.signal_payload.get("forecast_payload_sha256"),
        "forecast_model_sha256": signal.signal_payload.get("forecast_model_sha256"),
    }
    present_forecast_binding = {key for key, value in forecast_binding.items() if value is not None}
    if present_forecast_binding and len(present_forecast_binding) != len(forecast_binding):
        raise StrategyPipelineError("forecast decision binding requires ID, payload hash, and model hash")
    if present_forecast_binding:
        for field in ("forecast_payload_sha256", "forecast_model_sha256"):
            value = forecast_binding[field]
            if (not isinstance(value, str) or len(value) != 64 or
                    any(char not in "0123456789abcdef" for char in value)):
                raise StrategyPipelineError(f"forecast decision binding {field} must be lowercase SHA-256")
        if not isinstance(forecast_binding["forecast_id"], str) or not forecast_binding["forecast_id"].strip():
            raise StrategyPipelineError("forecast decision binding ID is required")
        decision_payload.update(forecast_binding)
    raw_exit_policy = signal.signal_payload.get("option_exit_policy")
    if raw_exit_policy is not None:
        try:
            exit_policy = OptionExitPolicy.from_dict(raw_exit_policy)
        except (IndexOptionMonitorError, TypeError) as exc:
            raise StrategyPipelineError(f"candidate option exit policy is invalid: {exc}") from exc
        if (exit_policy.position_id != signal.decision_id or
                exit_policy.instrument_id != signal.symbol or exit_policy.quantity != signal.quantity or
                exit_policy.quantity_unit != signal.quantity_unit):
            raise StrategyPipelineError("candidate option exit policy differs from candidate identity or size")
        decision_payload["option_exit_policy"] = exit_policy.as_dict()
        decision_payload["option_exit_policy_sha256"] = exit_policy.sha256
    cross_asset_risk = signal.signal_payload.get("index_portfolio_risk")
    if cross_asset_risk is not None:
        cross_asset_evidence = signal.signal_payload.get("index_portfolio_risk_evidence")
        if (not isinstance(cross_asset_risk, dict) or
                cross_asset_risk.get("schema") != "fb.index-portfolio-risk-verdict.v1" or
                not isinstance(cross_asset_risk.get("policy_sha256"), str) or
                not isinstance(cross_asset_risk.get("evidence_sha256"), str) or
                not isinstance(cross_asset_evidence, dict) or
                cross_asset_evidence.get("evidence_sha256") != cross_asset_risk.get("evidence_sha256")):
            raise StrategyPipelineError("index cross-asset risk evidence is malformed")
        decision_payload["index_portfolio_risk"] = cross_asset_risk
        decision_payload["index_portfolio_risk_evidence"] = cross_asset_evidence
    forecast_fields = {"decision_at_utc", "predicted_return_fraction", "predicted_cost_fraction",
                       "forecast", "model_sha256", "cost_model_sha256"}
    if forecast_fields.issubset(manifest):
        decision_payload["expected_value_forecast"] = {
            "candidate_id": str(signal.signal_payload.get("candidate_id", signal.decision_id)),
            "version": signal.signal_payload.get("forecast_version", 1),
            "forecasted_at_utc": manifest["decision_at_utc"],
            "predicted_return_fraction": manifest["predicted_return_fraction"],
            "predicted_cost_fraction": manifest["predicted_cost_fraction"],
            "expected_net_fraction": str(
                Decimal(manifest["predicted_return_fraction"]) - Decimal(manifest["predicted_cost_fraction"])
            ),
            "forecast": manifest["forecast"],
            "model_sha256": manifest["model_sha256"],
            "cost_model_sha256": manifest["cost_model_sha256"],
        }

    runner.decide(
        session_id=session_id,
        strategy_id=spec.strategy_id,
        decision_id=signal.decision_id,
        outcome="TRADE" if allowed else "WITHHELD",
        input_event_ids=input_event_ids,
        decided_at=decided_at,
        reason_codes=() if allowed else reason_codes,
        payload=decision_payload,
    )
    runner.record_decision_manifest(
        session_id=session_id, decision_id=signal.decision_id, manifest=manifest
    )
    runner.record_risk_verdict(
        session_id=session_id,
        decision_id=signal.decision_id,
        verdict_id=str(risk.get("verdict_id", f"{signal.decision_id}:risk")),
        allowed=allowed,
        policy_id=str(risk.get("policy_id", "")),
        policy_sha256=str(risk.get("policy_sha256", "")),
        reason_codes=reason_codes,
        assessed_at=risk.get("assessed_at", decided_at),
        risk_model_evidence=risk_model_evidence,
    )
    if not allowed:
        return CandidateExecution(intent=intent, receipt=None)
    receipt = runner.execute_paper_intent(
        session_id=session_id,
        order_id=intent.intent_id,
        decision_id=signal.decision_id,
        side=signal.side,
        quantity=signal.quantity,
        quantity_unit=signal.quantity_unit,
        **execution,
    )
    return CandidateExecution(intent=intent, receipt=receipt)
