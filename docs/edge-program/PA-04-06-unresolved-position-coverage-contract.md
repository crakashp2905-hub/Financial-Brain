# PA-04-06 unresolved-position coverage contract

The canonical snapshot exit-coverage adapter now treats each unresolved source
position as a blocking coverage gap. It does not infer an instrument, quantity,
policy, monitor, fill, or settlement from unresolved metadata. The gap identity
is `UNRESOLVED:<source_event_id>` and the reason code is
`UNRESOLVED_POSITION_REQUIRES_RECONCILIATION`.

The report exposes `unresolved_position_count` separately from projected open
positions. `complete` remains false whenever an unresolved source position is
present, even if the snapshot's `positions` collection is empty. Invalid or
duplicate source event IDs fail the audit instead of collapsing evidence.

Acceptance command:

```powershell
python -m pytest --basetemp .pytest-pa0406-unresolved-coverage tests/test_exit_coverage.py tests/test_canonical_portfolio_ledger.py tests/test_portfolio_aggregate_risk_budget.py -q
```

Result: 43 passed. Ruff, targeted mypy, and `git diff --check` passed.

This closes one audit omission only. PA-04-06 remains partial until all paper
books feed one authoritative position inventory, each open position has a
restartable monitor, NAV-based exceptions are audited across books, and
operational recovery drills are recorded.
