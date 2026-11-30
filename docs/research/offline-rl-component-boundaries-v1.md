# Offline-RL component boundaries v1

`learning.offline_rl_components` separates tabular value estimates, target-value
snapshots, action support masks, and supported policy distributions. It defines
typed gradient batches bound to a model hash, Adam first/second moments and step
state, deterministic seeded parameter initialization, finite-number validation,
and global gradient-norm clipping.

These contracts are not yet consumed by `learning.iql` or `learning.target_q`;
those modules retain their own reference update loops. No neural optimizer,
checkpoint migration, trainer integration, or rights-eligible market dataset is
claimed here. The components are research scaffolding and cannot authorize
policy deployment.
