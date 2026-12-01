# SL-14-17 catastrophic-loss gate acceptance

## Acceptance behavior

The offline-RL approval gate requires a hashed risk report, CVaR point estimate, CVaR uncertainty, risk budget, worst observed episode loss and maximum allowed episode loss before a policy can advance beyond research. It compares `CVaR + uncertainty` with the risk budget and rejects a worst episode loss above its explicit cap. A positive forward economic result or frequent small wins cannot override these hard risk failures.

Rejection leaves the policy in `RESEARCH_ONLY`. A pass can reach only the existing shadow or human-review stages; the gate never authorizes live execution.

## Verification

- `python -m pytest tests/test_offline_rl_gate.py -q`: 10 passed, including upper-CVaR uncertainty and catastrophic-episode rejection after a successful forward-economics receipt.
- `ruff check src/financial_brain/learning/offline_rl_gate.py tests/test_offline_rl_gate.py`: passed.
- `mypy src/financial_brain/learning/offline_rl_gate.py`: passed.
- `git diff --check`: passed.

## Trust boundary

The gate validates typed bounds and carries the risk-report digest into its own output digest. The caller remains responsible for validating that the supplied risk metrics came from the named report and a valid prospective risk process. This approval gate is not live-trading authorization.
