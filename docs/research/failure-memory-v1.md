# Research failure memory v1

`financial_brain.research.failure_memory.FailureMemory` stores hash-chained, append-only
failure events in SQLite. Each event binds the family, canonical exact-variant identity,
mechanism identity, reason, source/result artifact hashes, timestamp, and evidence quality.
`adjust_priority(score, exact_variant_sha256)` applies `score / (1 + direct_failed_repeats)`.
The key is the full behavior-defining variant: same-family siblings and changed mechanisms
receive no repeat penalty. Summary-only evidence cannot apply a penalty. The store is local;
its hash chain is tamper-evident, not external custody.

## Imported evidence

`scripts/research/import_four_node_failures.py` imports the 128 Four-Node India v1 rows from
`docs/strategies/four_node/results/grid.json`. The recorded discovery and validation net
means are negative after the report's 14 bps round-trip assumption. Every imported record
retains the exact choices and metrics. It also explicitly marks the 2024+ TEST metrics as
contaminated exploratory results and records that the original NPZ market arrays are absent.
Thus this is memory of what the committed report says, not an independent replay.

The checklist's v2/v3 summary says no after-cost variant succeeded, but this checkout does not
contain row-level variant identities, parameter snapshots, or machine-readable failure reasons
for those runs. They are intentionally not fabricated into exact-hash penalties. Other
intraday ideas can be recorded through `FailureRecord` when their trial identity and evidence
are available. The memory module is not yet connected to `agents.research_budget.allocate`;
the caller must supply exact identity and apply the returned adjusted priority. Promotion or
capital decisions must continue to use the existing preregistration and validation gates.
