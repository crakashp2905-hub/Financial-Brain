# Tabular IQL reference v1

`learning.iql.fit_tabular_iql` provides a deterministic implicit-Q-learning
reference on typed logged transitions. It iterates in-dataset Bellman targets,
uses only logged `(state, action)` keys, estimates each state's value by a
bounded scalar expectile solve over logged-action Q values, and extracts
advantage-weighted action probabilities only for actions observed at that state.
The advantage temperature and maximum weight are explicit frozen inputs.

Terminal rows never bootstrap. Rewards, discounts, expectiles and weights are
validated; rewards beyond the configured numerical bound fail closed. Input
order does not affect the canonical dataset/report hash. Output is explicitly
research-only and never authorizes promotion.

This is a small tabular reference, not a neural/production IQL trainer. The
repository does not yet wire it to rights-eligible market replay, authenticated
propensity logging, paired OOS evaluation or forward paper cohorts. Synthetic
unit fixtures establish equations and contracts only, not a trading edge.
