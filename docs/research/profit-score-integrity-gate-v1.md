# Profit score integrity gate v1

`evaluate_forward_evidence_gate` now requires a source-linked, checksum-valid
`fb.profit-integrity-report.v1` before it can return `profit_claim_eligible: true`.
The report must explicitly show zero unresolved economic exposures, cash
mismatches, fabricated closes, unknown order outcomes, and missing broker
permissions. Missing controls, nonzero counts, invalid source hashes, or an
invalid report checksum keep the gate red.

The report is supplied by the caller. The gate validates its shape and hashes,
but does not prove the source snapshots are authentic, fresh, complete, or
bound to the same portfolio session. The forward session runner and profit
score pipeline do not yet populate it from their reconciled order and accounting
ledgers. This is a fail-closed integration point, not evidence that any live or
paper book has passed the controls. The gate never authorizes broker access or
capital.
