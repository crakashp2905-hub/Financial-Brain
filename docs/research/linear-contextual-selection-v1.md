# Linear contextual selection

`select_linear_ucb` fits per-action ridge reward models from logged after-cost
rewards, reports the posterior mean and standard-error scale, and scores arms by
mean plus a configured uncertainty bonus. `select_linear_thompson` samples from
the corresponding Gaussian reward posterior. Both return deterministic-seeded
behavior probabilities capped by a configured maximum and retain CASH in the
candidate set. A cash-only set returns CASH with probability one.

Action vectors must use a frozen, normalized feature schema and supported
eligible arms. The module is a research selector only: it carries no broker or
paper authorization, does not enforce prospective evidence classes, and does
not persist observations. Calibration, propensity-aware evaluation, and shared
bandit-context/arm-registry integration remain necessary before any paper use.
