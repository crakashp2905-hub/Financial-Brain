# Agent paper recommendations v1

Agent paper operations use only four recommendation values: `PROPOSE`, `WATCH`, `NO_TRADE`, and `EXIT_PROPOSAL`. Every operation must carry a typed, evidence-hashed `OwnershipGate` naming the owning paper account. A blocked ownership decision requires explicit reason codes.

`PaperOperation.eligible_for_paper_intent` is true only for `PROPOSE` or `EXIT_PROPOSAL` when the ownership gate is eligible. `WATCH` and `NO_TRADE` are never actionable. The contract does not expose broker order methods; the `PaperOperator` interface only records an operation.

## Verification

Contract tests cover all four values, allowed versus blocked ownership, missing ownership evidence and rejection of live-order recommendation labels. This is an agent contract; downstream paper adapters must still preserve and enforce the eligibility result when wired.
