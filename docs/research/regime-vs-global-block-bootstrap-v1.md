# Regime-conditioned versus global policy comparison v1

`compare_regime_to_global()` compares paired portfolio outcomes from two distinct,
frozen policies. It subtracts explicit transaction costs from gross returns and
bootstraps the per-session paired net difference with a deterministic circular moving
block bootstrap. This retains within-block session dependence instead of applying
the independent-episode interval used by sequential OPE.

The trial ID, preregistration hash, trial number, and fixed family budget are required.
The preregistration timestamp must precede both policy freeze and every evaluation
decision. The per-trial interval uses Bonferroni-adjusted alpha from the declared
trial budget. Session ordinals must be consecutive; one complete paired portfolio
outcome per session is required, and the policies must each have a unique receipt.
The output identifies regimes, session counts, after-cost means, block length,
replicate count, adjusted interval, and a deterministic report hash.

The preregistration hash is caller supplied and is not yet verified against a
protected trial registry. The production runner does not feed these paired sessions,
and no live-market result is claimed. Therefore SL-11-13 remains PARTIAL.
