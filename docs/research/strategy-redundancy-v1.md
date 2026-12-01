# Strategy redundancy and effective idea count v1

`analyze_strategy_redundancy` compares candidate transform histories using exact shared availability timestamps and a caller-pinned decision cutoff. Every history binds a source-manifest SHA-256. Threshold and minimum observations are explicit; no market-independent correlation threshold is silently treated as an empirical finding.

A same-source pair of momentum-family transforms whose positive Pearson correlation reaches the configured threshold is reported as an invalid redundant-filter pair. Hypotheses are clustered only when every measured cross-feature pair between them clears the threshold (complete-linkage behavior). The report includes declared and effective economic-idea counts, pairwise correlations, evidence hashes, coverage gaps and its own content hash.

Missing or short histories never imply independence or redundancy. Uncovered hypotheses remain separate in the conservative effective count, and pre-outcome access is blocked until feature-history coverage is complete. A report containing invalid redundant momentum filters is retained for audit, but the baseline ledger refuses an outcome permit for that candidate.

This diagnostic is a historical feature-dependence screen, not a causal test, multiple-testing correction, proof of a tradable edge, or guarantee that two ideas are economically identical. Correlation is only meaningful for the exact observation window and source evidence carried by the report.
