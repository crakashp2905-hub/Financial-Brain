# Append-only candidate research manifest v1

The strategy candidate registration event in `BaselineTrialLedger` stores a hash-chained research manifest before an outcome permit can be issued. The manifest preserves the raw researcher prompt, serialized typed AST, parent candidate IDs, generated-code SHA-256, economic rationale and a typed cost estimate.

The cost estimate records its source-bound effective cost schedule bundle, a separate evidence hash, basis, round-trip notional, named per-side/round-trip components (brokerage, exchange transaction, regulatory, taxes, spread, slippage and market impact), and a total upper bound that covers those components. Registration rejects a mismatch between the estimate's schedule hash and the preregistered suite.

Prompt, rationale and lineage fields have explicit size/count bounds. Each registration event is protected by the existing append-only SQLite hash chain. `read_candidate_manifest` verifies the complete chain and the manifest content hash before returning data. Updates are represented by a new event/trial record; existing registration events are never edited.

This is local tamper evidence, not an external signature, independent timestamp, protected write ACL, or authenticated researcher identity. Generated code itself is not stored or executed; its SHA-256 is stored alongside the strategy AST. The raw prompt may contain sensitive research material and should remain in an access-controlled ledger in deployed environments.
