# Training risk-limit freeze v1

`learning.risk_limit_freeze` snapshots a canonical risk-limit configuration at
training start and verifies contiguous, hash-chained epoch records. Unchanged
limits are recorded without approval. A change requires the existing
`Approval` contract with kind `TRAINING_RISK_LIMIT_CHANGE`, a trusted Ed25519
human signature, and an exact scope over training ID, old/new configuration
hashes, and epoch. The signed approval receipt hash is included in the event
chain. Timestamps and current configuration must match the verified chain head.

This is a training-control contract, not a durable storage service or an OMS
integration. Callers still need to persist the state, consult the configured
trust roots, and halt on verification failure. An approved change is visible
and audited; it does not imply that the change is safe or calibrated.

The tabular IQL trainer now accepts a frozen risk-limit training state and
includes its verified chain head and current configuration hash in the learner
report digest. If the chain includes a limit change, the trainer requires
external trusted actor public keys and re-verifies the retained signed approval
receipt before and after fitting. `RiskLimitTrainingStateStore` persists
immutable hash-chained snapshots in SQLite, restores the latest valid state,
and rechecks signatures before a resumed fit. Reports trained without this
state remain explicitly unbound to these risk controls. Deployment trust-root
wiring and mandatory enforcement across every trainer are still outstanding.
