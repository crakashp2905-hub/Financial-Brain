from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.agents.contracts import (
    EvaluationResult,
    Evaluator,
    ExperimentReceipt,
    ExperimentRequest,
)
from financial_brain.agents.gated_evaluator import GatedEvaluator
from financial_brain.agents.rejections import ResearchGateInputs

NOW = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
H = "a" * 64


def request(trial_id="trial-1"):
    return ExperimentRequest(trial_id, "hypothesis-1", H, H, H, NOW)


def receipt(*, status="COMPLETED", trial_id="trial-1"):
    return ExperimentReceipt(trial_id, "run-1", status, H, NOW, NOW + timedelta(minutes=1))


def gate_inputs(**overrides):
    values = dict(
        effective_sample_size=80,
        minimum_sample_size=30,
        leakage_detected=False,
        data_fresh=True,
        rights_allowed=True,
        expected_gross_edge_bps=20,
        expected_cost_bps=5,
        action_safe=True,
        evidence_sha256="b" * 64,
    )
    return ResearchGateInputs(**(values | overrides))


def test_gated_evaluator_implements_contract_and_returns_pass_with_bound_evidence():
    evaluator = GatedEvaluator(lambda _request, _receipt: gate_inputs(), clock=lambda: NOW)

    assert isinstance(evaluator, Evaluator)
    result = evaluator.evaluate(request(), receipt())

    assert isinstance(result, EvaluationResult)
    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert result.evidence_sha256 == "b" * 64
    assert result.evaluated_at_utc == NOW


def test_gated_evaluator_returns_every_stable_reason_code_for_blocked_candidate():
    evaluator = GatedEvaluator(lambda _request, _receipt: gate_inputs(
        effective_sample_size=0,
        leakage_detected=True,
        data_fresh=False,
        rights_allowed=None,
        expected_gross_edge_bps=5,
        expected_cost_bps=10,
        action_safe=False,
    ), clock=lambda: NOW)

    result = evaluator.evaluate(request(), receipt())

    assert result.status == "BLOCKED"
    assert result.reason_codes == (
        "INSUFFICIENT_SAMPLE",
        "LEAKAGE_DETECTED",
        "STALE_DATA",
        "MISSING_RIGHTS",
        "EXCESSIVE_COST",
        "UNSAFE_ACTION",
    )


@pytest.mark.parametrize("status", ["FAILED", "INCOMPLETE", "REJECTED"])
def test_noncompleted_run_is_inconclusive_without_invoking_gate_provider(status):
    def unexpected_provider(_request, _receipt):
        raise AssertionError("gate provider must not run for a non-completed experiment")

    evaluator = GatedEvaluator(unexpected_provider, clock=lambda: NOW)

    result = evaluator.evaluate(request(), receipt(status=status))

    assert result.status == "INCONCLUSIVE"
    assert result.reason_codes == (f"EXPERIMENT_{status}",)
    assert result.evidence_sha256 == H


def test_gated_evaluator_rejects_receipt_for_another_trial():
    evaluator = GatedEvaluator(lambda _request, _receipt: gate_inputs(), clock=lambda: NOW)

    with pytest.raises(ValueError, match="trial IDs must match"):
        evaluator.evaluate(request("trial-a"), receipt(trial_id="trial-b"))
