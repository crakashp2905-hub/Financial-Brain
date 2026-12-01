# Prospective research acquisition priority v2

`fb research-campaign allocate-budget` ranks new experiment proposals and allocates abstract research units. It does not execute strategies, access market data, run backtests, or authorize capital or orders. Historical returns, Sharpe, P&L and win rate are not accepted as priority inputs.

## Required proposal evidence

Every proposal pins a prospective evaluation contract (data manifest and cutoff, cost model, baseline, metric, minimum observations and protocol), prior-evidence strength, expected information gain, economic-plausibility score, available sample count, estimated round-trip costs in basis points and novelty score. Plausibility, novelty, sample count and execution cost each point to distinct SHA-256-bound evidence references. Sample and cost references must match the data-manifest and cost-model hashes in the evaluation contract. These inputs are declared assessments; the allocator does not certify their source quality, independently count usable observations, or authenticate the hashes.

## Deterministic priority

For a proposal with sufficient declared sample, the score is:

```text
economic_plausibility
* min(available_sample_observations / minimum_observations, 1)
* novelty
* expected_information_gain
* prior_evidence_strength
* 1 / (1 + estimated_round_trip_cost_bps / 25)
* 1 / sqrt(1 + prior_family_resource_units)
```

Each judgment score is constrained to `[0, 1]`; sample counts must be positive; estimated costs must be finite and non-negative. The 25 bps cost scale is a transparent ranking constant, not a claim about Indian-market transaction costs. The first pass covers the best candidate in each family; additional whole experiments use the same priority ordering subject to period and per-family caps and the one-funded-mechanism rule. Stable identifiers break ties.

The multiplicative score gives every named input a direct, monotone effect. A low plausibility, sample, novelty, information-gain or prior-evidence score reduces priority; a higher cost also reduces it. These scores select which research to attempt, not which strategy to trade. No allocation is evidence that an idea is profitable.

## Versioning and use

New requests use `fb.research-budget-request.v2`; reports use `fb.research-budget-plan.v2`. The ledger replays the versioned selection semantics on every read. Existing v1 entries remain verifiable under their original formula, while new v1 submissions are rejected as read-only. The example request is synthetic and its hashes are placeholders.

```text
fb research-campaign allocate-budget \
  --request docs/research/examples/research-budget-allocation.v2.json \
  --ledger .financial-brain/research-budget.sqlite \
  --output research-budget-report.json
```

The SQLite ledger is append-only at the application layer, hash-chained and revalidated for semantic consistency. It is not externally timestamped, signed or protected against replacement of the full database file. Resource units remain manually declared effort slots, not metered compute, human time, money or market exposure.
