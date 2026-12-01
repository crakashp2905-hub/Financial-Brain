# Offline learned, cloned, and legacy policy comparison v1

`compare_offline_policy_actions()` compares the learned candidate, behavior clone,
and legacy behavior policy on the same ordered decision IDs, state hashes, and
feasible action sets. All three policies need distinct frozen identities before
the first evaluation decision. The input rejects sequence gaps, duplicate IDs,
chronology errors, and any policy action outside the same decision's support.

The deterministic report includes pairwise action agreement, per-episode action
switch rates, learned-versus-legacy divergence count, and a hash of the common
state/action support manifest. It does not score against a random-action agent.
This contract intentionally computes no reward, return, or simulator rollout:
`economic_performance` remains `NOT_ESTIMATED_ACTION_COMPARISON_ONLY` and
`simulator_rollout_included` is false. Economic comparison and counterfactual
simulation belong to separate evaluation pathways.
