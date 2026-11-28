# Paper incident classification and fix-or-disable contract

## Classification and ownership

`IncidentLifecycleLedger` classifies incidents as DATA, SIGNAL, RISK, EXECUTION, ACCOUNTING, SECURITY, or OPERATIONS and severity LOW, MEDIUM, HIGH, or CRITICAL. Opening an incident requires an accountable owner, a strategy SHA-256 or global `*` scope, a concise summary, occurrence time, and evidence hash.

## Containment, repair, and closure

The ledger is append-only and hash chained. An incident must be contained once using STRATEGY_DISABLED, ACCOUNT_HALTED, RISK_REDUCED, or DATA_SOURCE_QUARANTINED. Active scoped incidents block new paper sessions and paper intents; global scope blocks all strategies. Repair requires verification evidence from a person other than the assigned owner. Closure is allowed only after that repair verification or permanent strategy disablement. A permanently disabled strategy remains disabled after incident closure. Timestamps cannot move backwards, duplicate identities cannot change content, and journal tampering fails closed.

## Release and runtime connection

Accounting incidents export as the unresolved monetary invariant register consumed by `evaluate_forward_evidence_gate`; any listed unresolved invariant keeps release RED. `ForwardSessionRunner` checks the ledger before session creation and checks again before persisting an order intent. A late incident therefore blocks new exposure even inside an already-open paper session. Existing positions remain subject to ordinary exit and reconciliation handling.

Verification: `tests/test_incident_lifecycle.py`;
`tests/test_forward_edge_session_runner.py` incident-entry regressions;
`tests/test_forward_evidence_gate.py`.
