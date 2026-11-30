# Frozen offline-RL search ledger v1

`learning.offline_rl_search` freezes a unique list of configuration hashes,
train and validation dataset hashes, timestamp, and deterministic seed before
any trial result. The number of configurations cannot be extended in the ledger.
Only TRAIN and VALIDATION stages are accepted; TEST/holdout results are
explicitly rejected. One result per configuration/stage is permitted, and every
failed run requires a failure reason. A plan is complete only when every
registered configuration has a TRAIN and VALIDATION result, including explicit
failures.

The plan and result events are stored in SQLite with full synchronous writes,
append-only triggers, unique constraints, and a SHA-256 event chain. Verification
rechecks plan identity, stage/config membership, sequence, event payload, and
hash-chain integrity.

The ledger does not generate/search configurations, prove that caller-provided
dataset hashes correspond to correctly embargoed chronological splits, execute
an optimizer, or select a final model. The offline-RL trainer and validated
train/validation pipeline are not integrated yet; this registry is a bounded
recording contract, not a profitability result.
