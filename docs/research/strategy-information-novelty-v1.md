# Strategy information novelty v1

SL-09-06 requires a candidate to say whether it adds a data source or only another transform of data already in the strategy. `FeatureInformationLineage` keeps the source-manifest hash and transform hash separate. Equal source manifests with a new transform are classified `NEW_TRANSFORM_SAME_SOURCE`; a new source manifest is `NEW_INFORMATION_SOURCE`; an identical pair is `DUPLICATE_FEATURE`.

Classification alone does not claim that a source has predictive value. `evaluate_marginal_information` compares incumbent and candidate squared-error forecasts on the same strictly chronological held-out observations. Each row binds a model training cutoff, decision time, feature availability time, and outcome time. Evidence must be hash-bound to the outcome manifest, both models, and the evaluation protocol. The report uses a deterministic Newey-West interval for paired loss improvement and returns `EXISTS`, `NOT_DETECTED`, or `INCONCLUSIVE`; insufficient data and intervals crossing the materiality threshold remain inconclusive.

This is a predictive-information diagnostic, not a causal result or a trading-edge certificate. It does not incorporate transaction costs, portfolio effects, or strategy-selection multiplicity. Those remain separate gates before a feature or strategy can be considered for paper deployment.

Run `pytest -q tests/test_strategy_information_novelty.py` for lineage, no-gain, positive-gain, insufficient-sample, time-leakage, fold-order, and report-hash checks.
