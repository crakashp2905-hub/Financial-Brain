# Regime-aware bandit cold start v1

`select_regime_aware()` counts mature reward observations for each action only in the
current frozen regime label. An arm below the configured minimum is reported as
`UNPROVEN` and receives zero probability. If no non-cash arm is proven for the current
regime, the policy emits CASH only; when the regime differs from the prior regime it
records `REGIME_CHANGE_COLD_START`. A prior regime's high reward cannot warm a new
regime. Proven current-regime arms still pass through the confidence-abstention rule.

This prevents conventional UCB uncertainty from making untested actions appear
artificially attractive in the regime-aware path. The selector assumes its history
contains mature and valid after-cost outcomes; it is not wired to the production
decision pipeline, and the regime classifier's quality is not established here.
Checklist item SL-11-14 therefore remains PARTIAL.
