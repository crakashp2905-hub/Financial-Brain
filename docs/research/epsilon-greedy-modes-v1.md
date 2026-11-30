# Epsilon-greedy modes

`epsilon_greedy_decision` has two deliberately separate modes. Offline benchmark
mode samples the finite available arm set using a deterministic seed and emits
the exact behavior probabilities for replay and off-policy evaluation. Shadow
mode samples only among eligible non-cash arms as an observation target; it
returns no selected action and is marked observation-only. With no eligible
non-cash arms it records cash and no observation candidate. Neither mode grants
physical execution permission.

CASH remains in the offline action set and wins greedy selection when its
declared score is highest, so exploration does not imply a forced trade. The
shadow mode never includes CASH in the exploratory observation distribution.
This policy is a benchmark primitive; durable decision/outcome logging,
propensity-aware evaluation, and runtime integration remain separate tasks.
