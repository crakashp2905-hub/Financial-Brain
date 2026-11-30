# Conservative Q support screen v1

`learning.bellman.conservative_q_values` implements the checklist's CQL-style
screening behavior: subtract a frozen non-negative penalty from Q estimates
outside the logged state/action support and leave supported estimates unchanged.
The toy contract test places an unsupported action above every supported action
before the penalty, then verifies that the supported action ranks highest after
screening.

This is an explicit support penalty operator. It is **not** the trained
Conservative Q-Learning objective, does not optimize a dataset-driven
log-sum-exp loss, and does not establish market generalization or profitability.
The broader trained-CQL work remains represented by subsequent checklist
requirements; this item only claims the support-penalization and toy-ranking
contract stated here.
