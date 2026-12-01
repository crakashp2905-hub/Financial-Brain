# Offline-RL trial artifact archive v1

`learning.trial_archive` stores trial payloads as immutable SHA-256-addressed
blobs and publishes a per-trial manifest only after every required role is
present: weights, data lineage, optimizer state, model card, and audit findings.
Trial identifiers cannot be overwritten. Verification checks manifest identity,
required roles, every content hash, and byte length. Publishing the manifest is
the archive commit point; an interrupted write may leave unreferenced blobs,
which do not constitute an archived trial.

The archive does not create model cards or findings, capture trainer state,
authenticate upstream data lineage, encrypt or replicate storage, or provide
disaster recovery. Those operations must be connected and operationally
validated before the archive can be considered a complete trial lifecycle.
