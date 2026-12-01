# Seeded offline-RL toy controls v1

`learning.offline_rl_toy_controls` creates deterministic synthetic panels for
pipeline checks. `ZERO_ALPHA_RANDOM_WALK` has no dependence of returns on the
logged signal; `KNOWN_ALPHA_SIGNAL` adds a configured signal-conditioned return
component. A seeded PRNG and canonical dataset hash make runs reproducible.
The signal/return spread is a basic positive-control diagnostic.

These controls check that research code can preserve a null and recover a
synthetic known effect. They are not market simulators, do not model Indian
market microstructure or costs, and cannot establish that an effect exists in
real trading. The tests are unit-level pipeline controls only.
