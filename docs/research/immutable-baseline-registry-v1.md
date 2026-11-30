# Immutable baseline registry

`BaselineRegistry` stores immutable baseline definitions in SQLite and records
registration and champion decisions in one append-only SHA-256 event chain.
Champion pinning requires a human reviewer ID, approval receipt hash, and
evidence hash. Replacing a champion requires the caller to identify the exact
current champion; previous labels remain in the event history. Baseline policy,
artifact, configuration, simulator, and cost schedule hashes form the frozen
definition identity.

The API intentionally accepts no RL training metrics, so new training curves
cannot silently move the baseline champion label. This is a local tamper-evident
ledger, not an externally anchored receipt or access-control system; production
review authorization, backup/restore, external anchoring, and integration with
all baseline/training reports remain required.
