# Shared-stepper learning baseline policy set v1

The learning baseline module now provides constant cash/no-trade, broad-market proxy
buy-and-hold, long-only momentum entry, volatility-scaled buy-and-hold, and a fixed-threshold
rule. Each is a deterministic policy over `TradingObservation` and can be evaluated through
the same `run_baseline_episode` stepper used by a candidate. Policies use only current
point-in-time observation features; the simulator supplies fills, costs, and realized reward.

The momentum feature/threshold, index proxy, target notional, volatility definition, and fixed
rule are explicit inputs. The policies do not claim a profitable edge or automatically produce
a matched comparison. Integrating their common universe, periods, costs, turnover, risk caps,
and report into the research evaluation workflow remains required.
