# Paper operations and kill-switch runbook

This is a read-only operator guide for Financial Brain's paper/research workflows.
It explains the controls currently implemented; it does not authorize live broker
orders or claim every legacy strategy is wired to the same latch. Physical broker
writes are denied by `financial_brain.execution.order_policy` build policy.

## First response

When a preflight, feed, ledger, order-state, or risk check is red or unknown:

1. Do not start another paper session or replay, and do not edit or delete ledger,
   kill-switch, incident, or evidence files to clear the warning.
2. Capture the command output, UTC time, strategy/session identifier, database
   path, and relevant event IDs. Preserve files before investigating.
3. Use only these read-only checks while the state is uncertain:

   ```text
   fb forward preflight --json
   fb forward report --as-of YYYY-MM-DD
   fb live status
   ```

   For a forward runner, inspect its append-only events and kill-switch state through
   the supported audit/report commands. Do not invoke a reset command as diagnosis.
4. Keep entries halted until the source of the failure is understood, data and
   accounting reconcile, and the required human approval/review has been recorded.
   This software does not automatically liquidate an existing paper position.

## Implemented strategy-level trip conditions

The legacy paper `risk.killswitch.evaluate` reports `OK`, `REDUCE` or `HALT`.
Its current default thresholds are:

| Condition | Implemented response |
|---|---|
| Peak-to-trough drawdown above 6% | `REDUCE` to 0.5 exposure |
| Peak-to-trough drawdown above 12% | `HALT`, zero proposed exposure |
| One-session loss greater than 4% | `HALT` |
| Data older than 3 sessions | `HALT` |
| Signal marked degraded | `REDUCE` |
| Realized slippage above 2x modeled slippage | `REDUCE` |

These checks run only when their required input is supplied. Missing inputs appear in
`checks_run` as not evaluated; an `OK` result is not proof that omitted checks passed.
The state file remains tripped until a human reset; an agent actor is rejected.

## Forward runner entry latch

`ForwardSessionRunner` persists a SQLite WAL, append-only, hash-chained entry latch in
the runner journal. Rejected risk verdicts with any of these codes trip it:
`DAILY_LOSS_LIMIT`, `DRAWDOWN_LIMIT`, `STALE_FEED`, `RECONCILIATION_MISMATCH`,
`LOST_HEARTBEAT`, `BROKER_STATE_UNKNOWN`, or `RISK_LIMIT_BREACH`. They map to the
stable stored reasons `DAILY_LOSS`, `DRAWDOWN`, `STALE_FEED`,
`RECONCILIATION_MISMATCH`, `LOST_HEARTBEAT`, `BROKER_STATE_UNKNOWN`, and
`RISK_LIMIT_BREACH`. While active, the runner rejects new sessions and
new paper intents. A reset requires a valid, scoped human `DISARM_RESET` approval and
evidence; journal-chain corruption fails closed.

An unresolved incident also blocks new scoped sessions and paper intents. The session
supervisor closes an incomplete session when the sourced market feed goes silent or
the sourced venue close is reached without a durable close. These controls stop new
paper exposure; they do not automatically cancel or close existing positions.

## Failure and degraded-mode responses

| Observation | Meaning / system behavior | Read-only operator response |
|---|---|---|
| Preflight check omitted, false, or unknown | Session start is rejected; omitted checks are recorded false. | Run `fb forward preflight --json`; resolve each named blocker before retrying. |
| Stale or silent market feed | Stale quotes produce no-trade; forward supervisor records an incomplete close after its silence threshold. | Preserve quote receipt/availability timestamps and the session report; do not substitute synthetic data for observed data. |
| Unknown broker/order state or lost acknowledgement | State remains unknown and new exposure is blocked; do not assume rejection or fill. Current build denies physical order writes. | Preserve identifiers and reconcile through read-only status/evidence. Never resend as a diagnostic. |
| Cash, position, or ledger mismatch | Risk denial may latch `RECONCILIATION_MISMATCH`; monetary release gate stays RED for unresolved invariants. | Freeze new paper entries, retain both source and canonical records, and request an independent reconciliation. |
| Kill latch active | New sessions/intents are blocked; existing positions are not liquidated automatically. | Record the active reasons and chain head. Repair the cause and use the scoped human approval path only after independent review. |
| Kill-latch chain malformed or tampered | State inspection fails closed. | Preserve the database unchanged and escalate for forensic recovery; do not rebuild or clear it in place. |
| Cost/slippage exceeds model | The legacy risk evaluator reduces exposure when the supplied ratio exceeds 2x. | Mark the cost model/quote evidence for review; do not increase size to recover losses. |
| Release evidence, data permission, or custody is missing | Readiness/release report remains RED or not ready, even if strategy metrics look positive. | Keep the run labeled research/paper and collect the missing evidence; do not interpret green strategy metrics as release approval. |

## Recovery boundary

Only a human may approve clearing a persistent forward latch. First identify the
triggering event, repair the cause, verify the journal and account/position evidence,
and record a reasoned approval scoped to the active latch. Incident repair verification
must be performed by someone other than the incident owner, or the affected strategy
must remain permanently disabled. Do not clear an unknown order, unresolved cash
invariant, or source-rights block by changing configuration alone.

## Scope gaps

The legacy JSON kill switch, forward SQLite latch, incident lifecycle, session
supervisor, and monetary release gate are separate controls, not one cross-desk/account
control plane. Some older strategies do not consume the forward runner latch. Thresholds
above are implementation defaults, not owner-approved account limits or investment
advice. Account-wide automatic position handling, universal legacy wiring, and external
broker reconciliation remain unverified. Use the most restrictive applicable response.

## Source and verification references

- `src/financial_brain/risk/killswitch.py`
- `src/financial_brain/forward_edge/persistent_killswitch.py`
- `src/financial_brain/forward_edge/session_runner.py`
- `src/financial_brain/forward_edge/incident_lifecycle.py`
- `src/financial_brain/execution/order_policy.py`
- `docs/forward-edge/OPERATOR.md`
- `docs/forward-edge/RUNBOOKS.md`
- `docs/edge-program/incident-lifecycle-contract.md`
- `tests/test_paper_operations_runbook.py`
