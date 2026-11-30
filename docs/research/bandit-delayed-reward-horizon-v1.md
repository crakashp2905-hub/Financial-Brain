# Bandit delayed-reward horizon contract

Trajectory rows can bind a realized reward to an immutable `RewardHorizonSpec`
that names the horizon unit, minimum elapsed units, minimum elapsed seconds,
and required resolution event. Resolved rewards are rejected when they mature
before that schedule, use a different resolution event, or make the next state
available before reward maturity. `build_trajectory_snapshot(...,
require_reward_horizon=True)` excludes resolved rows without a horizon from
training eligibility.

A monthly-book schedule can require exchange sessions and a monthly rebalance
close, so a 15-minute bar cannot satisfy its maturity requirements. Session
counts and resolution events still need to be generated from the authoritative
exchange calendar and reconciled to actual book/ledger close events. The
trajectory builder does not yet require the horizon flag by default; pipeline
integration remains open.
