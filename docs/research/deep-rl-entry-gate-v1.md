# Deep-RL research entry gate

`assess_deep_rl_entry` only returns `ALLOWED_FOR_RESEARCH` when a supervised or
simple-policy result has a positive matched after-cost lower confidence bound,
prospective session evidence, at least 100 effective observations, and at least
60 independent sessions by default. All thresholds are explicit inputs and the
decision binds hashes for the baseline registry, matched comparison, and outcome
evidence. Historical replay and ordinary local paper cannot open the gate.

An allowed result authorizes only proposing a research experiment. It does not
authorize a protected trial, trade execution, champion promotion, or a claim
that RL is better. The gate currently validates typed evidence metadata and
hash presence; protected source-receipt verification and integration with the
deep-learning trainer are still required.
