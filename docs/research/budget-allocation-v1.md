# Prospective research budget allocation v1

This page describes the historical v1 scoring policy. V1 requests are now read-only for
ledger verification; new allocations must use the v2 contract in
`budget-allocation-v2.md`. Existing v1 ledger entries remain verifiable.

`fb research-campaign allocate-budget` assigns abstract research units to sealed,
source-linked hypotheses. It is an experiment-planning control: it does not execute code,
run a backtest, use market feeds, or authorize capital or orders.

## Admission and ranking

Each proposal must be a new child hypothesis with a stable family and mechanism, at least
one SHA-256-bound prior-evidence reference, a declared prior-evidence strength of at least
0.5, positive expected information gain, and an evaluation contract that pins the data
manifest, UTC cutoff, cost model, baseline, primary metric, minimum observations, and
protocol version. Those evidence-strength and information-gain values are declarations;
the allocator does not verify the cited source's scientific quality. A researcher must
check them before relying on a plan.

The deterministic priority is:

```text
prior_evidence_strength * expected_information_gain
-----------------------------------------------------
sqrt(1 + prior allocator units funded to this family)
```

Historical return, Sharpe, P&L, win rate, and in-sample ranking are absent from the strict
proposal schema and cannot influence priority. The planner considers one candidate per
family in its first pass, applies a hard per-family cap in each named budget period, and
allows only whole experiments that fit the remaining budget. A hypothesis ID cannot be
submitted twice. A family/mechanism pair cannot receive a second allocation through this
ledger; a materially different mechanism needs its own identifier and rationale.

All submissions and decisions go to an append-only SQLite hash chain. Repeating a plan ID
with identical input is idempotent; changing its content is a conflict. Ledger
verification replays the selection policy from prior rows, so recomputing the local hash
chain after editing an allocation does not make the altered decision valid.

## Run

```text
fb research-campaign allocate-budget \
  --request docs/research/examples/research-budget-allocation.v2.json \
  --ledger .financial-brain/research-budget.sqlite \
  --output research-budget-report.json
```

Use a distinct `period_id` for each separately budgeted wave. Every request in one period
must repeat the same total unit budget and family share. `resource_units` are abstract
effort slots chosen by the research owner; the current runner does not meter CPU, GPU,
human hours, or cloud spend. Keep the ledger in protected project storage and back it up.
The checked-in example is synthetic: its IDs and repeated-character hashes are placeholders,
not cited evidence or approved hypotheses.

## Scope and known limits

The ledger builds a complete history only for allocations made through this v1 allocator.
It does not import the repository's contradictory historical totals (150 vs. 151) or
claim a complete historical candidate register; the existing search-space reconciliation
records that those historical data are incomplete. The allocator therefore provides a
prospective control from its first recorded plan, not a reconstructed global look budget.

The local hash chain detects corruption and semantically invalid edits but is not a
cryptographic signature or protection against replacing the entire SQLite file. Evidence
references bind declared hashes but do not authenticate source origin. The allocator is
decision support, not a claim that selected hypotheses are profitable or that planned
research effort was actually spent.
