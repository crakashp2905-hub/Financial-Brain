# Strategy source attribution v1

SL-09-08 asks which source actually drives an observed gain. `evaluate_source_attribution` accepts frozen held-out predictions for a full model, a targeted source-ablation model, and a model evaluated after conditional permutation of that source. It verifies that each permutation is the deterministic non-identity mapping from the declared seed, stays within the same fold and conditional stratum, and carries the donor's actual source value.

Every row records model training cutoff, decision time, source availability, stratum availability, and outcome time. The source family uses the canonical registry. Hash-bound evidence includes the source manifest, model, outcome manifest, evaluation protocol, permutation seed, observations, donor assignments, targets, and predictions. The report gives paired squared-error improvements and Newey-West intervals for both targeted ablation and conditional permutation.

`SOURCE_DRIVES_GAIN` requires both lower confidence bounds to clear the materiality threshold. `NO_MATERIAL_GAIN` requires both upper bounds not to clear it. Everything else, including small samples, is `INCONCLUSIVE`. This identifies predictive contribution in the tested held-out dataset; it does not establish causality, generalization beyond the test protocol, profitability, or execution viability.

Run `pytest -q tests/test_strategy_source_ablation.py` to verify donor mapping, within-stratum constraints, out-of-sample clocks, material contribution, no-gain and inconclusive outcomes, and report integrity.
