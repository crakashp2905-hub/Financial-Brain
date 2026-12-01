# Offline-RL six-algorithm matched action panel v1

`learning.offline_algorithm_panel.compare_offline_algorithm_panel` requires six
distinct frozen policy identities (CQL, IQL, behavior cloning, FQI, contextual
bandit, deterministic baseline) and the same chronological decision IDs, state
hashes, and feasible action sets for all six. It rejects sequence gaps, policy
actions outside support, duplicate decisions, and any policy frozen after the
matched evaluation starts.

The report provides pairwise action agreement, per-policy within-episode switch
rates, and a hash of the common sample. It reports
`NOT_ESTIMATED_ACTION_PANEL_ONLY`, no simulator rollout, and no promotion
authority. Action agreement does not establish economic improvement.

The panel currently consumes caller-supplied actions. It is not connected to
trained CQL/IQL/BC/FQI/bandit implementations or an authorized common dataset;
the algorithm implementations and market cohort are not yet all available.
Economic comparison requires a separate valid OPE or matched prospective
evaluation with its assumptions and costs recorded.
