# Offline-RL sensitivity grid v1

`learning.offline_rl_sensitivity` freezes a deterministic full-factorial grid
over support penalty, IQL expectile, Bellman discount, reward scale, action
discretization, and transaction-cost multiplier. The plan binds the grid to a
caller-supplied dataset hash, evaluator hash, UTC freeze time, and seed before
results are summarized. Every planned variant must have either a finite net
utility or a recorded failure; missing, duplicate, and unregistered outcomes
are rejected. Main-effect ranges are descriptive summaries and the analyzer
does not select a winner.

This is a planning and reporting contract, not a trial executor. It does not
prove that input hashes represent a chronological leakage-free split, perform
any algorithm fitting, guarantee comparable action discretizations, or include
real market outcomes. The report remains research-only and cannot authorize
promotion. A preregistered sensitivity run on approved, point-in-time market
data with costs and execution assumptions is still required for empirical
conclusions.
