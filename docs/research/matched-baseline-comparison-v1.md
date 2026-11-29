# Matched baseline comparison v1

`fb.evaluation.matched_baselines.compare_matched_baselines` compares a frozen strategy
cohort with four controls: simple N2 breakout, opening-range breakout, random-entry with
matched exposure, and no-trade. It consumes session-level results produced elsewhere; it
does not create signals or fetch bars.

## Input contract

The CLI accepts a JSON object with exactly `schema`, `manifest` and `rows`:

```json
{
  "schema": "fb.matched_baseline_input.v1",
  "manifest": {
    "universe_id": "frozen-universe-id",
    "period_start": "2024-01-01",
    "period_end": "2024-12-31",
    "capital_basis_inr": 1000000,
    "return_basis": "FIXED_CAPITAL_BPS",
    "dataset_sha256": "<64 lowercase hex characters>",
    "candidate_sha256": "<64 lowercase hex characters>",
    "cost_schedule_sha256": "<64 lowercase hex characters>",
    "protocol_sha256": "<64 lowercase hex characters>"
  },
  "rows": [
    {"session_id":"2024-01-02","arm":"FOUR_NODE","net_return_bps":1.2,"gross_exposure_inr_minutes":60000000,"trade_count":1},
    {"session_id":"2024-01-02","arm":"N2_BREAKOUT","net_return_bps":0.4,"gross_exposure_inr_minutes":60000000,"trade_count":1},
    {"session_id":"2024-01-02","arm":"OPENING_RANGE","net_return_bps":0.1,"gross_exposure_inr_minutes":45000000,"trade_count":1},
    {"session_id":"2024-01-02","arm":"RANDOM_MATCHED","net_return_bps":-0.2,"gross_exposure_inr_minutes":61000000,"trade_count":1},
    {"session_id":"2024-01-02","arm":"NO_TRADE","net_return_bps":0,"gross_exposure_inr_minutes":0,"trade_count":0}
  ]
}
```

Every session must contain exactly one row for each arm. Returns must already be net of
the same declared brokerage, taxes, spread, impact, financing and other applicable costs,
on the same fixed INR capital basis. A session with no trades is an explicit zero return.
The random arm's daily gross notional INR-minutes must match the candidate within 5% by
default. This does not match symbol, direction, volatility or liquidity exposure. The
report does not itself recalculate fills, costs, or exposure from raw orders; those
upstream records must be frozen and independently validated.

## Inference

The output reports paired candidate-minus-control mean net return in bps per market
session, total paired difference, trade/exposure totals, and familywise 95% confidence
intervals. Intervals use a five-session moving-block bootstrap and Bonferroni correction
across the four controls. A minimum of 20 paired sessions is required. The fixed seed,
bootstrap count, manifest hashes and a canonical order-invariant hash of every session-arm
row are included in the output, which is itself hashed.

Run with:

```powershell
python scripts/research/compare_matched_baselines.py input.json report.json
```

## Limits and current evidence

The result is an exploratory historical cohort comparison, not a promotion gate or a
profitability claim. It cannot un-contaminate a holdout already inspected, prove that the
input costs match actual fills, establish market-data rights, or demonstrate prospective
edge. `docs/strategies/four_node/results/README.md` states that the old 2024+ test column
was exposed across all 128 variants and that the original NPZ inputs are not in the
repository. No market comparison is published until a permitted, frozen input set is
available; synthetic unit fixtures test the calculation only.
