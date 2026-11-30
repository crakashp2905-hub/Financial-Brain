# Deterministic tabular FQI and FQE v1

`fitted_q_iteration()` implements repeated deterministic Bellman optimality
backups over only the logged state/action pairs. Repeated rows are averaged;
terminal rows use reward only, while nonterminal rows bootstrap from the maximum
supported next-state action value. The implementation never generates an unseen
state/action Q entry.

`fitted_q_evaluation()` implements repeated deterministic policy-evaluation
backups on compact tuples of discrete state bins. It follows the frozen policy
at each successor state instead of maximizing actions. If the policy chooses an
action missing from logged support, evaluation fails closed. This provides a
small tabular FQI and FQE baseline before neural function approximators.

The contract tests include hand-derived two-step and three-step returns,
terminal-state math, deterministic repeated runs, and unsupported action
rejection. These are mathematical fixtures. They do not validate market-data
rights, reward construction, quote execution, causal OPE, or profitability.
Real logged episode eligibility and policy evaluation remain separate gates.
