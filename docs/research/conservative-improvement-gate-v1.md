# Conservative policy-improvement gate v1

`learning.conservative_improvement` accepts a challenger only when its
estimated improvement minus a configured uncertainty multiple of standard error
strictly exceeds incremental cost plus the evaluation-error bound. Equality
fails closed. Rejected candidates select the named current champion, or CASH
when no champion identity is provided. The decision receipt is hash-bound and
never grants promotion authorization.

This arithmetic gate does not validate that the estimate, standard error, costs,
or evaluation-error bound are statistically/economically calibrated, nor does
it execute a policy switch. Those inputs must come from an independently
validated evaluation path before use in a trading workflow.
