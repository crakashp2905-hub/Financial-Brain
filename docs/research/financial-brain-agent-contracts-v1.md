# Financial-Brain agent interface contracts v1

`src/financial_brain/agents/contracts.py` defines runtime-checkable structural Protocols for all eight SL-03-01 roles: `ResearchAgent`, `HypothesisGenerator`, `ExperimentExecutor`, `Evaluator`, `PolicyRegistry`, `RiskGovernor`, `PaperOperator`, and `Auditor`. Shared immutable request/receipt types establish IDs, point-in-time clocks, content hashes, reason-coded outcomes, and typed evidence references.

The policy registry contract covers append-only artifact registration, state transition, status/artifact reads, and verification; the existing SQLite `learning.policy_registry.PolicyRegistry` structurally satisfies it. `PaperOperator` only records a bounded paper recommendation (`PROPOSE`, `WATCH`, `NO_TRADE`, or `EXIT_PROPOSAL`) and exposes no broker-order operation.

## Verification and scope

Eight tests validate structural protocol membership, existing registry compatibility, evidence availability clocks, timezone requirements, falsification conditions, run chronology, reason codes, and paper-only recommendation boundaries. Ruff and mypy pass.

This package defines interfaces and data contracts only. It does not implement or orchestrate the eight autonomous specialists, provide a unified event-sourced learning lifecycle, or grant execution/release permissions; those are separate checklist requirements.
