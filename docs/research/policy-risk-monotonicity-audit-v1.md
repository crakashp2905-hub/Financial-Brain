# Automated policy risk monotonicity audit v1

## Finding

The inspected automated degradation path is `ChampionGovernanceStore.automatic_rollback`. It restores the immutable safe strategy/model and clamps `max_risk_fraction` and `capital_fraction` to the minimum of the safe and current champion values. It always enters `SAFE_HOLD` with new entries disabled.

The other inspected policy limit mutation surfaces are approval-gated:

- `change_paper_champion` requires exact strategy enrollment approval and a separate exact-scope CAPITAL approval whenever risk or capital fractions change.
- `record_risk_limits_for_epoch` requires a separately signed, trusted human `TRAINING_RISK_LIMIT_CHANGE` approval for every changed training limit. Both the writer and state verifier check signature and exact scope.
- `validate_scale_approval` returns `HUMAN_APPROVED_PENDING_SEPARATE_DEPLOYMENT`; it does not change active capital.
- Intraday and options paper runners consume frozen operational limits. The intraday loss latch only disables new entries; options order admission rejects new risk when the configured budgets would be breached.

The source search covered policy/risk/learning modules and risk-limit, capital-fraction, drawdown and loss-limit writes across `src/financial_brain`; focused tests cover the automated rollback clamp, unapproved risk-limit increases, signed human approval, scaling remaining pending, and intraday loss latching.

## Limits

This is a repository source and test audit. It does not prove behavior of unreviewed runtime plugins, arbitrary external processes, or future code added outside the audited surfaces. Live trading is separately gated and is not authorized by this audit.
