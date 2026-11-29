# FeatureSnapshot contract v1

`FeatureValue` binds one scalar value to a canonical `FeatureDefinition` identity hash and version. It records the feature's observed and available timestamps, source IDs and SHA-256 hashes, declared data type, and missingness reason. `FeatureSnapshot` binds a unique set of those values to one decision timestamp and snapshot ID. Its generated missingness mask is true exactly when a feature value is null. The serialized representation is canonical and receives a deterministic SHA-256 snapshot hash.

The contract rejects data observed or available after the snapshot decision, availability preceding observation, source-less observed values, untyped/non-finite values, duplicate features/sources, invalid hashes, and missing values without a reason. Source references are bound per feature. `validate_asof` allows consumers to fail closed when a stored snapshot is requested for an earlier decision time.

## Limits

This is an immutable in-memory serialization contract. It is not yet integrated with all feature builders, persisted snapshots, ForwardSessionRunner, strategy decision manifests, correction/invalidation workflows, or replay/live parity. It proves the data a caller supplied is internally bound and time-valid; it does not independently verify that source hashes came from authorized raw market evidence or that the caller included every required feature.
