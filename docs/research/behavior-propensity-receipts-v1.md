# Behavior propensity receipts v1

Contextual and sequential off-policy evaluators require a typed
`BehaviorPolicyLoggingReceipt` for every decision. A receipt binds the decision
ID, behavior-policy ID/version, decision and logging timestamps, canonical
behavior distribution SHA-256, and source-event SHA-256. The logged
distribution must match the probabilities consumed by the estimator. Sequential
receipts also must match the decision timestamp and transition source-event
hash. Missing or mismatched receipts cause `NO_VALID_OPE` before any estimator
is returned.

This closes the prior gap where a caller could pass propensity numbers without
showing that the behavior distribution was logged at decision time. It does not
authenticate the source event or prove that a receipt is retained in an
append-only store; production callers must load receipts from a durable,
rights-compliant decision log and verify its source identity. The options
bandit's baseline-seed path currently does not carry such receipts and therefore
abstains in OPE. Synthetic contract tests use explicit test receipts only to
exercise estimator math; they are not trading evidence.

All OPE remains research-only. Positivity, effective sample size, weight,
uncertainty, dependence, multiplicity, and prospective deployment gates remain
separate requirements.
