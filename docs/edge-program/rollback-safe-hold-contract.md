# Champion rollback and safe-hold contract

`ChampionGovernanceStore.automatic_rollback` loads the locally persisted frozen safe policy, appends an immutable hash-chained transition, switches execution mode to `SAFE_HOLD`, and disables new entries and live execution. Supported triggers are DRIFT, OUTAGE, ACCOUNTING_MISMATCH, and MANUAL_PAUSE. State and the trigger remain available after SQLite close/reopen.

The rollback path uses the persisted policy record; it does not invoke model inference or require GPU acceleration. Its implementation is local SQLite and Python code. The acceptance test exercises every supported trigger and restart persistence.

Evidence: `src/financial_brain/forward_edge/champion_governance.py`; `tests/test_forward_edge_champion_governance.py::test_automatic_rollback_enters_safe_hold_and_blocks_new_orders`.

This documents the tested repository behavior; it does not claim external monitoring availability or production failover drills.
