# PA-04-17 unresolved-position risk audit contract

When the canonical portfolio ledger contains unresolved source positions, the
aggregate risk decision now includes a sorted, immutable `unresolved_positions`
audit alongside the existing `unresolved_position_ids`. Each row identifies
the source event, source system and payload hash, known asset/instrument/side/
quantity/time fields, and the recorded reason when available. Missing fields
remain null; no position details or fill facts are inferred.

The audit rows are included in `decision_sha256`, and any unresolved row keeps
the decision `BLOCKED_LEDGER_UNCERTAIN` with `order_permitted=false`. An
unresolved row with no source event ID is treated as a ledger read failure and
still fails closed. Returned rows are immutable to prevent post-decision edits.

Acceptance command:

```powershell
python -m pytest --basetemp .pytest-pa0417-audit-detail tests/test_portfolio_aggregate_risk_budget.py tests/test_forward_edge_order_journal.py tests/test_canonical_portfolio_ledger.py -q
```

Result: 37 passed. Ruff and targeted mypy passed.

PA-04-17 remains partial: the gate is not yet reconciled to broker books or
atomically enforced at every OMS and strategy order path.
