# Portfolio alpha redundancy v1

SL-09-11 compares candidate strategy net-return history with each accepted strategy on exact matched periods. It regresses each return path on common market and sector returns plus that strategy's own turnover, then reports raw return correlation, turnover-adjusted residual correlation, and all three factor betas/distances. Rank-deficient or under-sampled factor evidence is rejected instead of guessed.

Two distinct findings are surfaced:

- `alpha_duplicate`: high positive residual correlation after removing market, sector, and turnover effects;
- `shared_factor_overlap`: high raw correlation together with similar market and sector betas.

Shared factor concentration is not silently labeled duplicate alpha. Reports bind both strategy runs, factor and cost manifests, net return/turnover observations, outcome-availability clocks, and the audit cutoff. Inputs must already be net of costs and their outcome evidence must be available at the cutoff.

This comparison reports overlap for one candidate/accepted-strategy pair; orchestration across the whole accepted book remains the caller's responsibility. Correlation and factor loading are diagnostics, not proof of economic identity or a portfolio allocation recommendation.

Run `pytest -q tests/test_strategy_portfolio_redundancy.py` to verify duplicate residual alpha, shared-factor overlap, turnover adjustment, alignment, and cutoff enforcement.
