# Baseline training-period comparability

`BaselineTrainingSnapshot` records exact inclusive train, validation, and test
windows; row counts; per-split data and coverage hashes; universe; feature
schema; label definition; and cost schedule. `validate_comparable_training_snapshots`
rejects any difference across those fields and emits a deterministic comparison
identity. This prevents a declared comparison from pairing a longer or more
complete sample for one model with an older or thinner sample for another.

The contract verifies supplied identities; it does not calculate row coverage
from market data or prove the hashes reflect source contents. Existing baseline
reports have not all been made to require this contract yet, so use remains
partial until every trainer and report path is gated by it.
