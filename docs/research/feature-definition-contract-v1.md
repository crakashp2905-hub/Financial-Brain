# Feature definition contract v1

Checklist item: `SL-02-01` in `docs/edge-program/Financial_Brain_Unified_Master_Checklist_v3_0.md`.

`financial_brain.features.FeatureDefinition` is the canonical immutable metadata contract
for a derived market feature. Each definition binds a feature ID and version to a SHA-256
of the descriptive formula, bar window, market, forecast horizon, versioned input lineage,
bar lag, executable leakage-test references, and declared output type. A canonical JSON
representation yields a second identity hash over the entire contract.

Every input lineage record must name its source, schema hash, event-time field, and
availability-time field. `validate_input_times` rejects observations newer than the
declared lag cutoff and observations unavailable at the decision timestamp. The decision
and input timestamps must be timezone aware. A registry accepts identical retries and
rejects a feature ID whose contract changes; revisions require a new ID/version.

Formula strings are metadata only: the contract never evaluates them. The concrete feature
implementation remains reviewed code and must be covered by the referenced leakage tests.
The initial tests verify formula/hash immutability, required lineage, lag enforcement,
decision-time availability, and registry mutation rejection. This contract does not claim
that every existing feature has already been migrated into the registry.

Acceptance evidence: `docs/edge-program/SL-02-01-feature-definition-acceptance-2026-11-29.json`.
