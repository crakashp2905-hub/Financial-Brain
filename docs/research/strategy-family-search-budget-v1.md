# Strategy-family search budget v1

`BaselineTrialLedger` derives a stable research-family SHA-256 from the primary hypothesis category, normalized mechanism, predicted direction, failure regime, horizon, venue, asset class and instrument scope. Presentation labels and candidate thresholds do not create new families.

The first preregistered candidate freezes the global `max_total_evaluations` ceiling and that family's complete `SearchLimits`, including `max_candidates_per_family`. Later families may have their own stricter structural/generation/family caps, but cannot raise the global evaluation ceiling. Every registered generation consumes a deterministic number of candidate evaluations:

```text
generation_size + population_size * mutations_for_parent
```

The receipt's `evaluations_to_date` must equal the count reconstructed from the append-only global history; a separate family count enforces `max_candidates_per_family`. The resulting total must stay within both the family candidate cap and the global evaluation cap. Registration counts are charged before outcome access, so failed, rejected or inconclusive results do not restore the budget. A later trial cannot change any frozen ceiling; stale or agent-supplied counts cannot reset the budget. Outcome records preserve a typed disposition and are part of the same hash chain.

Every registration persists its family digest, ordinal, cumulative charge and frozen limits. `verify_chain()` replays these invariants in sequence in addition to checking event hashes. Legacy registrations without the new metadata are attributed from their stored canonical DSL and candidate-budget receipt. Their old limits are preserved; inconsistent or incomplete legacy history makes the chain ineligible for further registration rather than granting a fresh budget.

This is a local application-level guard. It does not authenticate who selected the first budget, isolate an agent from direct SQLite access, externally timestamp the chain or guarantee economic profitability. A new economic mechanism or market scope creates a distinct family key and therefore requires separate research governance.
