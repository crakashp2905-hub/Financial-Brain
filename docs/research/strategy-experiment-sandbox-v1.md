# Strategy experiment construction sandbox v1

The experiment adapter composes the immutable OCI sandbox with a hash-bound research dataset manifest. The manifest records each artifact's relative path, SHA-256, declared role, point-in-time receipt, and feature IDs. Before launch, every requested artifact is checked against its root and hash; symlinks, out-of-root paths, modified bytes, undeclared features, and mismatched candidate grammar are rejected.

Phases are explicit:

- `CONSTRUCTION` mounts only feature data and training labels. Validation and test labels are not passed in the worker payload or mounted as container inputs.
- `VALIDATION` requires the protected backtest permit to verify against the exact grammar, dataset manifest hash, protocol hash, and decision time; it mounts validation labels but not test labels.
- `FINAL_TEST` uses the same verification and may mount the separately classified test labels.

The OCI runtime remains network-disabled, read-only, resource-bounded, digest-pinned, and restricted to individually mounted read-only files. There is no unsandboxed fallback. The policy trusts the artifact-role catalog recorded by the pre-registered dataset manifest; deployments must create that manifest from a trusted ingestion/projection path so a label-bearing file cannot be mislabeled as feature-only. This adapter does not claim to inspect arbitrary file contents and infer their semantic role.

Run `pytest -q tests/test_strategy_experiment_sandbox.py` to verify construction label denial, permit-gated validation/test mounts, phase-specific label selection, hash verification, task binding, and non-networked OCI command construction.
