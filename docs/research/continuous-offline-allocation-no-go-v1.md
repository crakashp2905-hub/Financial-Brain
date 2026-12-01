# Continuous offline-allocation learner decision: no-go

**Checklist item:** SL-13-03  
**Decision date:** 2026-11-30  
**Decision:** Do not implement TD3+BC or BCQ yet.

The checklist makes continuous-action constraints conditional on behavior data
and compute justifying them. Those prerequisites are not met:

- `docs/edge-program/learning-behavior-dataset-adequacy-v1.md` finds no
  populated, end-to-end offline-RL behavior cohort. The in-memory bandits are
  not a durable continuous-allocation dataset; ordinary bars and historical
  strategy signals do not supply chosen continuous actions, propensities, fills,
  and reconciled rewards.
- `learning.discrete_trading_env` exposes the finite
  `HOLD/ENTER/REDUCE/EXIT/CASH` action set. No continuous allocation behavior
  policy or support model is evidenced.
- `pyproject.toml` lists PyTorch only in an optional forecasting extra. The repo
  has no continuous-RL compute/profile study, hardware allocation, or benchmark
  demonstrating a compute need or a viable cost/benefit for TD3+BC/BCQ.

Implementing a continuous-action learner now would invent an action distribution
without observed support and would not satisfy the conditional requirement. The
correct outcome is NO-GO until a lawful, durable continuous-allocation policy
dataset and a measured compute/benefit case exist. Re-evaluate this decision when
both prerequisites are available. This decision does not block discrete
research-only IQL/FQI work and is not a profitability conclusion.
