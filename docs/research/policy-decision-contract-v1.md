# PolicyDecision contract v1

The agent API exposes a frozen `PolicyDecision` carrying a policy and instrument identity, one of the four controlled recommendations, a calibrated-action probability distribution, expected net excess in basis points, nonnegative uncertainty, rupee capacity and risk budget, typed evidence provenance, and an `available_at_utc` clock.

Probability mappings are copied into immutable sorted mappings, must contain finite values in `[0, 1]`, and must sum to one. Provenance must be nonempty and may not become available after the decision's availability clock. Invalid metrics or missing evidence fail closed.

This is a typed output contract; calibration quality, capacity truth, and the upstream evidence values must be established by the evaluator and its evidence pipeline.
