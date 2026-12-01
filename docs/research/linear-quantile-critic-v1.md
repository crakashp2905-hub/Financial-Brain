# Linear quantile critic v1

`learning.quantile_critic` is a locally implemented full-batch linear
quantile-regression critic for offline research. It learns one coefficient
vector per predeclared quantile using a quantile-Huber objective, deterministic
gradient steps, optional L2 regularization, fixed finite target/prediction
bounds, and a canonical training-data hash. At inference, independently fitted
quantiles are sorted to remove quantile crossing and clipped to the declared
financial-return bounds.

This is a simple linear critic, not a neural/categorical distribution learner.
No optimizer checkpointing, calibrated uncertainty, chronological split, real
portfolio episode source, or promotion evidence is supplied. Synthetic tests
verify numerical behavior only, not market usefulness.
