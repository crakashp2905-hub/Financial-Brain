# Offline Q-inference domain guard v1

`guard_offline_q_inference()` gates a finite offline Q-value decision against a
frozen training manifest. It requires the chosen instrument class, option
contract identity when relevant, leverage, quote-regime label, feasible action
set, finite Q values, and a per-action state-support receipt.

Inference is rejected to the configured safe action when an option contract was
not observed in training, requested leverage exceeds either the training support
or absolute cap, the quote regime is unseen, any Q action is infeasible or
outside logged state/action support, Q uncertainty exceeds its frozen maximum,
required values are missing, or the safe fallback itself is unavailable. A
rejected decision contains reason codes and no Q value. Successful output is
research-only and does not authorize broker orders.

The guard relies on caller-supplied frozen training identities and support
receipts; it does not independently prove those datasets are representative or
that the observed option contract has equivalent liquidity/Greeks across time.
Contract tests establish refusal behavior, not market-risk calibration.
