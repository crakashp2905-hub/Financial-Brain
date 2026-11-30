# Episode-bootstrap Q uncertainty v1

`learning.q_uncertainty.bootstrap_q_uncertainty` groups net Q estimates by
episode and state/action, averages within episode, then resamples independent
episode estimates with a frozen seed to produce a percentile interval. Missing
state/action support is rejected; fewer than the configured minimum independent
episodes produces no interval. An action is marked capital-eligible only if its
lower bound exceeds the frozen threshold and all input rows state that costs are
reconciled.

The output is deterministic and explicitly does not authorize policy promotion.
It only returns an eligibility boolean; it does not size a position, allocate a
portfolio, or grant execution permission. The interval assumes the supplied
episodes are independent and the Q inputs are comparable net estimates. The
module does not verify the external accounting receipt behind `costs_reconciled`
or the independence of episodes, and is not yet connected to the offline-RL
trainers or market replay pipeline. It is a research gate, not evidence of an
edge.
