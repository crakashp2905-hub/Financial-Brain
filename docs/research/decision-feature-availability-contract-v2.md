# Decision feature availability contract v2

New decision manifests use `fb.decision.v2` and declare a sorted, nonempty `feature_ids` list, a deterministic `feature_schema_sha256`, and one `feature_evidence` record per declared feature. Each record binds the feature ID/version and definition hash to an AVAILABLE value hash and source event hashes with observed, available, and evaluation clocks, or to an explicit MISSING reason and evaluation time. The validator requires exact ID coverage, source hashes that match the manifest source set, and availability no later than the decision.

`ForwardSessionRunner` accepts only v2 for newly captured session decisions and requires the LIVE_PAPER decision payload’s policy feature IDs and schema hash to equal the canonical manifest. `execute_candidate` compares those values against the candidate signal’s feature contract before recording. Historical `fb.decision.v1` manifests remain canonical-readable for audit but cannot be newly attached to a session.

## Verification

The decision manifest, runner, strategy pipeline, paper-book adapter, and synthetic fixture adapter are updated. Focused contract and pipeline tests cover tampering, missing evidence, source mismatch, temporal ordering, schema compatibility, and policy-manifest mismatch. The affected regression set passes 185 tests; Ruff and mypy pass.

## Remaining gaps

- The feature schema is not yet cryptographically bound to each model binary or a trusted model registry. The candidate adapter supplies expected IDs, while the paper-book adapter currently copies the declared contract from its manifest.
- A MISSING record proves that the caller recorded a reason and evaluation time; it cannot independently prove the provider did not publish the feature.
- The manifest stores a value hash rather than the feature value. Reproduction requires a separately retained, permissioned feature snapshot and source set.
- Every learned policy/training and inference path has not yet been migrated or audited against this contract.
- Historical manifests remain readable as v1 but have no feature availability evidence; they must not be counted as feature-complete.

The implementation is an integrity and point-in-time guard, not independent attestation or proof of strategy profitability.
