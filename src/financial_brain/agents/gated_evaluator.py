"""Evaluator adapter that makes shared fail-closed research gates actionable."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from .contracts import EvaluationResult, ExperimentReceipt, ExperimentRequest
from .rejections import ResearchGateInputs, evaluate_research_gate


class GatedEvaluator:
    """Apply the shared rejection taxonomy to completed experiment receipts.

    The provider must assemble point-in-time gate inputs and an evidence digest for
    the exact request/receipt pair. Non-completed experiment runs are inconclusive
    and never reach the gate provider.
    """

    def __init__(self, gate_inputs: Callable[[ExperimentRequest, ExperimentReceipt], ResearchGateInputs],
                 *, clock: Callable[[], datetime] | None = None) -> None:
        self._gate_inputs = gate_inputs
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def evaluate(self, request: ExperimentRequest, receipt: ExperimentReceipt) -> EvaluationResult:
        if request.trial_id != receipt.trial_id:
            raise ValueError("experiment request and receipt trial IDs must match")
        evaluated_at = self._clock()
        if receipt.status != "COMPLETED":
            return EvaluationResult(
                trial_id=request.trial_id,
                status="INCONCLUSIVE",
                evidence_sha256=receipt.artifact_sha256,
                reason_codes=(f"EXPERIMENT_{receipt.status}",),
                evaluated_at_utc=evaluated_at,
            )

        inputs = self._gate_inputs(request, receipt)
        gate = evaluate_research_gate(inputs)
        return EvaluationResult(
            trial_id=request.trial_id,
            status="PASS" if gate.eligible else "BLOCKED",
            evidence_sha256=gate.evidence_sha256,
            reason_codes=tuple(code.value for code in gate.rejection_codes),
            evaluated_at_utc=evaluated_at,
        )


__all__ = ["GatedEvaluator"]
