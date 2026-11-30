# Behavior-cloning validation v1

`evaluate_behavior_cloner()` evaluates either frozen behavior-cloning model on
rights-cleared, mature holdout transitions whose decision episodes were not used
for training. The holdout cutoff is explicit and must follow the training cutoff.
Synthetic and deterministic-fixture evidence is rejected.

The report includes action agreement, multiclass Brier score for represented
classes, expected calibration error with frozen bin count, state coverage inside
training feature min/max bounds, action-change rate and trade-action rate proxies,
and the sum of rewards observed for the logged behavior actions. These action and
state coverage metrics describe the supplied holdout only.

The action-change and trade-action rates are not share turnover. The logged reward
sum is not a counterfactual result for the cloned policy. When the clone selects an
action other than the logged action, its return is unknown; the report therefore
sets `policy_economic_performance` to
`NOT_IDENTIFIED_NO_COUNTERFACTUAL_ACTION_OUTCOMES`. No P&L, alpha, or profitability
claim is inferred from imitation quality. Genuine prospective paper outcomes and
valid alternative-action counterfactuals remain external empirical prerequisites.
