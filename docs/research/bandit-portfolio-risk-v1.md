# Bandit portfolio risk v1

`project_bandit_portfolio()` adapts eligible strategy arms to the existing bounded
risk allocator. It uses each arm's expected net alpha, volatility, CVaR loss,
instrument identity, and correlation cluster, together with a frozen correlation
matrix and explicit portfolio, single-name, cluster, CVaR, and volatility limits.
The output includes per-arm weights, cluster totals, active limit reason codes, and
a deterministic receipt that binds the risk inputs, as-of clocks, correlation
evidence hash, matrix, and policy.

Caps apply to the portfolio allocation across arms. Three momentum strategies in
one correlation cluster therefore share one cluster budget; they cannot each receive
the full market exposure independently. The allocation remains a paper proposal and
does not authorize physical execution.

The helper is not yet wired into the production bandit selector or session runner.
Its as-of clocks and evidence hashes are caller supplied; the caller must source and
persist the risk/correlation snapshots before deployment. SL-11-11 remains PARTIAL
until that integration is demonstrated.
