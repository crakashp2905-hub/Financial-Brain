# Champion rollback and safe-hold contract

`ChampionGovernanceStore.automatic_rollback` loads the locally persisted frozen safe policy, appends an immutable hash-chained transition, switches execution mode to `SAFE_HOLD`, and disables new entries and live execution. Supported triggers are DRIFT, OUTAGE, ACCOUNTING_MISMATCH, and MANUAL_PAUSE. State and the trigger remain available after SQLite close/reopen.

The rollback requires explicit identities for every active and unknown paper order. It records cancellation requests for active orders and marks unknown orders for reconciliation. A request is not treated as a cancellation: a later `resolve_rollback_order` event must carry a terminal OMS state and source-event digest for every order before rollback is marked complete. OPEN, PARTIAL, SUBMITTED, UNKNOWN, and CANCEL_REQUESTED remain pending and keep the system in SAFE_HOLD. Paper champion changes are rejected while any order is pending.

Governance initialization pins the independent live-account release SHA-256 in immutable SQLite metadata. Paper champion changes and rollback events copy that pin and hard-code `live_enabled=false`; no governance API can replace or authorize the live release. The rollback store stages intent and accepts OMS resolution evidence; it does not itself submit broker cancellations or prove the authenticity of a caller-supplied OMS digest. Physical broker writes remain controlled by the separate hard-disabled order policy.

The rollback path uses the persisted policy record; it does not invoke model inference or require GPU acceleration. Its implementation is local SQLite and Python code. The acceptance test exercises every supported trigger and restart persistence.

Evidence: `src/financial_brain/forward_edge/champion_governance.py`; `tests/test_forward_edge_champion_governance.py::test_automatic_rollback_enters_safe_hold_and_blocks_new_orders`, `test_staged_rollback_waits_for_every_paper_order_resolution_and_never_changes_release`, and `test_live_release_pin_cannot_be_replaced_after_initialization`.

This documents the tested repository behavior; it does not claim external monitoring availability or production failover drills.
