# Tabular fitted Q evaluation

`fitted_q_evaluation` evaluates a fixed deterministic policy over a finite action
set using iterative Bellman backups. State is an explicit tuple of one to eight
nonnegative integer bins, making the approximation compact and reviewable. At
each successor state, the target follows the declared policy action; it does not
maximize over actions as fitted Q iteration does. Repeated logged state/action
rows are averaged. A target action absent from logged support is rejected rather
than extrapolated.

This is a small tabular FQE primitive, not a learned function approximator,
causal off-policy estimator, market-edge finding, or promotion gate. Its input
transitions must represent chronological paper episodes with mature,
after-cost rewards, and discretization/policy choices must be frozen before
evaluation. Until real episode data, coverage diagnostics, and a prospective
baseline comparison are wired into the research pipeline, results are
method-level only and must not be interpreted as evidence of sequential edge.
