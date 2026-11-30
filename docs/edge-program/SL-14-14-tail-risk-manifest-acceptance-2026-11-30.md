# SL-14-14 tail-risk decision manifest acceptance

## Decision contract

New forward-session decisions require canonical `fb.decision.v3` manifests. Each v3 manifest includes the expected tail-loss fraction, its uncertainty fraction, the configured risk budget, and a SHA-256 digest of the typed risk evidence. The canonical digest covers these fields. Legacy v1/v2 manifests remain readable for historical compatibility, but the production runner rejects them for new decisions.

Before a paper approval is recorded, the runner re-evaluates typed risk evidence. It requires both tail-loss values, compares the estimate, uncertainty, and risk budget to the manifest, verifies the evidence digest, and forces a denial when evidence is missing, malformed, mismatched, or over budget. The strategy-to-paper adapter applies the same binding before it can submit an intent. A rejected decision is journaled as withheld and cannot create a paper order.

Synthetic fixture decisions explicitly carry synthetic risk evidence; those values are test fixtures, not market estimates. This change enforces the manifest and approval invariant. It does not claim that upstream tail-loss estimation is statistically calibrated or prospectively validated.

## Verification

- `python -m pytest tests/test_decision_manifest.py tests/test_risk_model_guard.py tests/test_forward_edge_strategy_pipeline.py -q`: 56 passed.
- `python -m pytest tests/test_forward_edge_pipeline_compat.py -k historical_fixture_runs_through_runner_without_changing_legacy_contract -q`: 8 passed.
- `python -m pytest tests/test_forward_edge_session_runner.py -q --basetemp .pytest-sl03-manifest-final-20261130`: 144 passed.
- Ruff and mypy pass on the changed source and test modules.
- `git diff --check` passes.
