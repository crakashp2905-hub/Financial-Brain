# Canonical feature event batches v1

`FeatureEventBatch.build` converts an unordered collection of source events into one
deterministic view at an explicit `as_of` clock. It excludes future-available events,
sorts visible history by event time/sequence/identity, collapses byte-equivalent event
retries, and rejects an event ID reused with different content.

Corrections use a new event identity and an explicit `supersedes_event_id`. A correction
must be available strictly after its parent and target the same instrument. At an
earlier `as_of`, the original remains active; once the correction becomes available,
the new event supersedes the old in the active input batch while both remain in visible
history. Conflicting corrections and missing parents fail closed. Batch hashes bind the
as-of clock, active inputs, and visible event identities.

## Limits

This is a deterministic in-memory input-batch contract, not a durable event store or
automatic recomputation service. Every caller must supply the correction's parent
history and invoke the batch builder before feature calculation. The contract is not yet
wired into all feature families, `ForwardSessionRunner`, streaming bars, or caches;
crash/restart behavior and end-to-end corrected-feature invalidation remain unverified.
