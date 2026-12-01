# Strategy similarity clustering v1

`research.strategy_similarity.cluster_similar_strategies` compares immutable, source-prepared candidate profiles across five dimensions: input-feature Jaccard, aligned action/exposure behavior, trade-signature Jaccard, sector-exposure cosine similarity, and aligned net-return path/correlation similarity.

The default thresholds are deliberately conservative: feature overlap `0.80`, behavior `0.90`, trade overlap `0.60`, sector `0.80`, P&L `0.80`, and mean composite `0.82`. Every dimension must be present and meet its own threshold before two non-identical semantic strategies are treated as dependent. Missing trades/P&L or insufficient aligned history are reported as missing and do not imply similarity. Identical semantic trial hashes are always clustered, even when outcome evidence is sparse, because they are duplicate trial definitions.

Clustering uses deterministic complete linkage. Every cross-pair between two proposed clusters must qualify before they merge; a chain A≈B and B≈C does not force A and C into one cluster. Results include pair-level metrics, evidence completeness, clusters, and an adjusted count of independent candidates.

This is a candidate-dependence screen, not a statistical independence proof or an alpha/profitability test. The caller is responsible for supplying correctly aligned, complete, point-in-time decisions, trades, sector exposures, net returns and semantic hashes. P&L similarity needs at least two common sessions; a constant path has no Pearson correlation and uses only normalized path similarity. Candidate-level dependence and economic evidence remain separate.

The pure-Python complete-linkage implementation is capped at 512 candidates, 100,000 observations per profile collection, and an estimated 100 million pairwise evidence rows. It fails closed above these bounds; larger universes need an indexed/compiled similarity backend rather than silently sampling pairs.

Executable tests are in `tests/test_strategy_similarity.py`.
