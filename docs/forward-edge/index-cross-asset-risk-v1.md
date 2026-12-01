# Index-option cross-asset paper risk gate

Every `execute_index_forecast_candidate` call now requires both a frozen
`index_cross_asset_risk_policy` in the session configuration and a content-addressed
`cross_asset_exposure_evidence` object in its risk input. Missing policy, data, dimensions,
freshness, or hashes deny routing before the strategy pipeline. A measured cap breach is
recorded as a `WITHHELD` decision with explicit reason codes and creates no OMS order.

## Frozen session policy

The exact policy schema is `fb.index-cross-asset-risk-policy.v1`. It includes a policy ID,
maximum age, total gross cap, unresolved-gross cap, required canonical keys, and per-key
absolute-net and gross INR caps. Keys use uppercase namespaced identifiers such as
`INDEX:NIFTY_50`, `INDEX:BANKNIFTY`, `BETA:NIFTY`, `SECTOR:FINANCIALS`, and
`ISSUER:INE009A01021`. The policy is part of the frozen session constraints and therefore
covered by the run-config digest.

## Point-in-time evidence

The caller supplies current book and candidate net/gross exposure vectors, total gross,
unresolved gross, as-of/observed/received/available timestamps, hashes for the canonical
portfolio snapshot and candidate risk inputs, and source references. The evaluator checks
that all required dimensions are present for both the current portfolio and the candidate,
each gross vector bounds its absolute net, and timestamps are available by decision time and
within the frozen freshness limit. It then checks post-trade absolute-net and gross caps per
dimension and the total/unresolved exposure caps.

For options, candidate factor values must be sourced delta-equivalent INR; for stocks and ETFs,
the candidate and existing-book vectors must include the configured index beta, issuer/sector,
and applicable look-through dimensions. Current exposures should be built from the canonical
cross-desk snapshot and its sourced `InstrumentLookthrough` records. Missing Greeks,
constituents, sleeve coverage, or dimensions must not be encoded as zero; the policy's required
keys and unresolved-gross cap are intended to make such omissions visible and deny unsafe
entries. `build_index_portfolio_risk_evidence` converts a canonical cross-desk snapshot and its
sourced `InstrumentLookthrough` records into these vectors. It verifies the exact snapshot
digest, derives signed/gross factors per position, calculates current instrument gross as
mark × multiplier × absolute quantity, carries unresolved exposure, and includes component
source references. It rejects missing position mappings and unavailable/future components.
Candidate total gross remains a separately sourced instrument-notional input; overlapping
factor gross values are not summed to estimate account notional. The current forecast route
still accepts sealed evidence from its caller: canonical-ledger snapshot retrieval and provider
look-through are not wired into the route yet.

The route adds the evidence digest to the canonical decision manifest's source list and both
the full input vectors and computed risk verdict to the immutable decision payload. The raw
inputs therefore remain available to reproduce the exposure calculation from the journal. A
denied aggregate verdict is combined with the existing typed tail-risk verdict; it cannot turn
another risk denial into an approval.

## Limitations

The evaluator verifies content hashes, clocks, dimensions, and arithmetic, but those hashes do
not independently authenticate the provider or the exposure calculation. A trusted adapter
must derive point-in-time Greeks, issuer/sector links, ETF look-through, and total portfolio
gross from permitted sources, including every relevant paper sleeve. Daily loss/drawdown
kill-switch evidence remains a separate risk input and is not replaced by this exposure gate.
Prospective coverage, route integration that builds evidence from the runner's canonical paper
ledger, and independent source/clock attestation remain required before the checklist item can
be considered complete.
