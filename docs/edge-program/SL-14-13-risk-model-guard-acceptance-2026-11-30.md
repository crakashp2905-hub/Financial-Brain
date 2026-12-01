# SL-14-13 risk-model guard acceptance

## Scope

This package adds an independent fail-closed evidence guard for risk-model health, observation completeness, observed position correlation, tail-loss budget and explicit model errors. The output is deterministic and hashes all supplied evidence. It can permit research or paper eligibility only; live execution is always denied by this component.

## Verified behavior

- Missing covariance, missing observations, an unmet observation floor, missing/excess correlation, missing tail-loss evidence, a breached risk budget, or any declared model error blocks eligibility with a machine-readable reason.
- Malformed, non-finite, out-of-range or untyped evidence is rejected rather than treated as healthy.
- Multiple simultaneous failures are all retained and the same evidence produces the same SHA-256 digest.
- Adversarial tests are in `tests/test_risk_model_guard.py`.

## Limitations

The current OMS `risk_gate.Context` has no portfolio covariance matrix, expected-tail-loss estimate, or uncertainty fields. The forward paper-session runner does not yet pass portfolio-level risk evidence through this guard. Therefore these tests establish the guard's local contract, not end-to-end paper-runner enforcement, and the checklist item remains **PARTIAL**. No claim of strategy profitability or live-trading authorization is made.

## Acceptance commands

```powershell
python -m pytest tests/test_risk_model_guard.py -q
ruff check src/financial_brain/learning/risk_model_guard.py tests/test_risk_model_guard.py
mypy src/financial_brain/learning/risk_model_guard.py
```

The status ledger records command results and the SHA-256 of this acceptance document.
