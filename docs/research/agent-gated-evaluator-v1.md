# Shared reason-coded gated evaluator v1

`agents.GatedEvaluator` implements the shared `Evaluator` contract and applies `evaluate_research_gate` to completed experiment receipts. Its input provider must supply the exact request/receipt's point-in-time sample, leakage, freshness, source-rights, net-of-cost, and action-safety evidence. The returned `EvaluationResult` carries the evidence digest and deterministic rejection codes. A candidate passes only when every gate passes; any failed gate returns `BLOCKED` with all reasons.

Failed, incomplete, and rejected experiment receipts return `INCONCLUSIVE` with an explicit `EXPERIMENT_*` reason and do not invoke the gate provider. Mismatched trial IDs are rejected. This adapter evaluates an experiment result; it does not register, promote, authorize a paper order, or certify profitability.

## Remaining integration

Strategy validators and the campaign runner still have local gate paths and are not yet required to use this evaluator. SL-03-06 remains PARTIAL until those pathways share the same gate inputs and evidence lineage.
