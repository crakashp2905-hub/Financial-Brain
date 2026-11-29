# Feature schema migrations and lineage correction v1

`FeatureMigrationRegistry` applies explicit, one-version-at-a-time JSON transformations.
Supported operations are `RENAME`, `DROP` and `ADD_DEFAULT`; arbitrary executable code
is not accepted. Each migration has a deterministic SHA-256 over its identity, entity,
versions and operation payloads. Applying a chain returns input/output content hashes
and the ordered migration hashes, and fails closed for missing, ambiguous or
non-applicable steps.

`FeatureLineageIndex` records immutable `FeatureSnapshot` hashes and the exact source ID
and content-hash pairs used by their features. A correction receipt names the previous
and replacement source hashes and the affected snapshot IDs. Repeated correction IDs
are idempotent; conflicting reuse is rejected. Invalidated snapshots remain preserved
for as-issued historical audit, while `is_valid` prevents them from being treated as
current materializations.

## Limits

This is a deterministic in-memory contract. It is not yet integrated with DuckDB
migrations, the raw data lake's correction event path, durable feature snapshot storage,
all feature caches, or replay/ForwardSessionRunner rebuild orchestration. Correction
receipts and lineage indexes are not crash-durable. End-to-end automatic invalidation
therefore remains incomplete.
