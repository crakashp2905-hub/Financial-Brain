# Shared reason-coded gated evaluator v1

`agents.GatedEvaluator` implements the shared `Evaluator` contract and applies `evaluate_research_gate` to completed experiment receipts. Its input provider must supply the exact request/receipt's point-in-time sample, leakage, freshness, source-rights, net-of-cost, and action-safety evidence. The returned `EvaluationResult` carries the evidence digest and deterministic rejection codes. A candidate passes only when every gate passes; any failed gate returns `BLOCKED` with all reasons.

Failed, incomplete, and rejected experiment receipts return `INCONCLUSIVE` with an explicit `EXPERIMENT_*` reason and do not invoke the gate provider. Mismatched trial IDs are rejected. This adapter evaluates an experiment result; it does not register, promote, authorize a paper order, or certify profitability.

## Remaining integration

The fixture-only `agents.research_campaign.Campaign` now requires the same typed gate inputs, emits reason-coded `REJECTED` outcomes, and prevents a gate-rejected candidate from counting as an evaluated failure. Negative fixture results include the canonical `ResearchOutcome` machine record, bound to explicit fixture evidence and evaluation timestamps. The record always carries `FIXTURE` evidence tier and `promotion_authority: false`; fixture runs cannot emit `CANDIDATE` or `PAPER_CONFIRMED`. Durable outcome archive v3 preserves the typed record and gate evidence while continuing to verify legacy v1/v2 rows. Production strategy validators and prospective campaign integrations still need trusted evidence lineage. SL-03-06 and SL-03-18 remain PARTIAL until those pathways are wired.
