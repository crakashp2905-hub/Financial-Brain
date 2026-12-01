# Training risk-limit freeze v1

`learning.risk_limit_freeze` snapshots a canonical risk-limit configuration at
training start and verifies contiguous, hash-chained epoch records. Unchanged
limits are recorded without approval. A change requires an `Approval` with kind
`TRAINING_RISK_LIMIT_CHANGE`, a trusted Ed25519 signature, and an exact scope
over training ID, prior/new configuration hashes, and epoch. The signed
approval receipt hash is included in the chain.

Both policy-learning entry points enforce the control. `fit_tabular_iql`
requires a verified risk-limit training state and includes its digest in its
report. `fit_constrained_tabular_iql` additionally names the active risk-limit
field and rejects any training row whose limit differs from the frozen current
configuration. It passes the same state and trusted keys to IQL, so the nested
report and outer constrained report bind the same chain head. The learner
re-verifies the state after fitting.

`RiskLimitTrainingStateStore` persists immutable hash-chained snapshots in
SQLite, restores the chain after restart, and rechecks approval signatures.
Missing state, missing trusted keys for an approved change, a mismatched row
limit, or altered chain fails closed.

Public keys are supplied by the training caller; deployment wiring to a
central identity/configuration service is separate platform work. This module
does not claim that an approved limit is safe or calibrated, nor that any
resulting policy is profitable.
