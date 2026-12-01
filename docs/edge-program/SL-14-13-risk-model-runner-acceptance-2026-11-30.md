# SL-14-13 paper-runner risk-model guard acceptance

## Integrated control

`ForwardSessionRunner.record_risk_verdict` now evaluates typed `RiskModelEvidence` before persisting any allowed paper risk verdict. Missing or invalid evidence, unavailable covariance, incomplete observations, an unmet observation floor, missing or excessive observed correlation, missing or over-budget tail-loss estimates, and explicit model errors turn the verdict into a denial. Denials retain the guard result and full typed evidence in the immutable risk record, add a risk-model block reason, and trip the existing paper risk kill switch. Paper intents require the persisted allowed verdict, so a blocked model cannot create an intent.

The canonical strategy-to-paper adapter requires typed evidence before it can declare a candidate risk-approved. The synthetic fixture adapter passes clearly identified synthetic risk evidence for compatibility replays. The guard and runner never authorize live execution.

## Verification

- `python -m pytest tests/test_risk_model_guard.py tests/test_forward_edge_strategy_pipeline.py -q`: 25 passed.
- `python -m pytest tests/test_forward_edge_session_runner.py -q --basetemp D:\\Finance-Brain\\.pytest-sl03-risk-full-20261130`: 143 passed before the final added model-solver integration case; the full runner suite is rerun for this package.
- `python -m pytest tests/test_forward_edge_pipeline_compat.py -k historical_fixture_runs_through_runner_without_changing_legacy_contract -q`: 8 passed.
- Ruff, mypy and `git diff --check`: passed.

Adversarial runner coverage blocks absent/invalid evidence, missing observations, a correlation shock, tail-budget breach and a declared covariance solver failure before paper intent creation.
