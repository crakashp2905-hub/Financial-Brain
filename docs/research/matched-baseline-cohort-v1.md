# Matched baseline cohort runner

`run_matched_baseline_cohort` runs every declared deterministic baseline over the
same episode initial observations, starting flat with identical declared INR
capital. It shares one simulator stepper and one explicit unresolved-fill
policy identity across every run. The report protocol hash binds the cohort,
simulator, policy IDs, initial observation hashes, capital, unresolved-fill
policy, and step limit. At each decision point, the harness hashes exogenous
available information (market features, evidence, timestamp, health, uncertainty,
and remaining time) and rejects policy runs whose information paths diverge.
Policy-dependent holdings and cash are allowed to differ as outcomes.

The supplied stepper must be deterministic and isolate/reset simulator state
for each replay. Its implementation remains caller-owned; the policy identity
string for unresolved fills is recorded but not cryptographically reconciled to
the simulator configuration yet. Production comparisons therefore still need
the real paper simulator adapter, immutable fill-policy binding, shared
multi-session episode manifests, and prospective cohort execution.
