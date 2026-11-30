# SL-14-14 tail-risk decision manifest acceptance

## Implemented contract

The forward decision custody manifest now requires two decimal-string fields: `expected_tail_loss_fraction` and `tail_loss_uncertainty_half_width`. Both must be finite bounded fractions, and their sum cannot exceed one. They are part of the canonical field list and manifest digest, so editing either value changes the signed identity. Missing or malformed values cannot construct a manifest.

The local historical fixture pipeline carries explicitly synthetic values for its synthetic fixture sessions. These values are test data; they are not estimates for actual market sessions.

## Verification

- `python -m pytest tests/test_forward_edge_f04.py tests/test_forward_edge_pipeline_compat.py -q`: 33 passed.
- `ruff check src/financial_brain/forward_edge/decision_custody.py src/financial_brain/forward_edge/pipeline.py src/financial_brain/forward_edge/fixtures.py tests/test_forward_edge_f04.py`: passed.
- `mypy src/financial_brain/forward_edge/decision_custody.py src/financial_brain/forward_edge/pipeline.py`: passed.
- Canonical fixture signatures were regenerated after the intentional manifest schema change.

## Remaining limitation

The production forward-session runner does not yet calculate calibrated expected tail loss and uncertainty or supply them to the approved decision manifest. This change makes those fields mandatory in the custody schema; it does not fabricate them or establish calibration. The checklist item remains **PARTIAL** until estimator-to-runner integration and calibration evidence exist.
