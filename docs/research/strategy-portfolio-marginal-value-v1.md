# Candidate marginal value in an accepted portfolio v1

SL-09-10 evaluates a candidate against the already accepted exposure book. It requires unique accepted base exposures, a separate unaccepted candidate exposure, a frozen gross-exposure limit, and matched forward outcomes for the base portfolio and the combined portfolio. Outcome observations must all occur after the declared as-of cutoff.

The comparison calculates both books' net returns from gross return less their complete cost amounts, then reports marginal net return and its dependence-robust interval. It separately reports volatility and maximum drawdown. A preregistered mean-variance utility (`net return - risk_aversion * net_return² / 2`) is evaluated on each period; utility is never presented as economic net alpha. The result is `INCREMENTAL_VALUE`, `NO_INCREMENTAL_VALUE`, `RISK_LIMIT_BREACH`, or `INCONCLUSIVE`.

The evidence hash binds accepted positions, candidate size, outcome rows, as-of cutoff, candidate/book/data/cost hashes, and evaluation protocol. This is a portfolio comparison contract. It cannot prove results for a live book unless the supplied snapshots and forward outcomes are complete and authorized.

Run `pytest -q tests/test_strategy_portfolio_marginal.py` to verify accepted-book attribution, after-cost accounting, risk and exposure limits, timestamp cutoffs, and insufficient-sample behavior.
