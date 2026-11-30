# Index forecast to paper OMS route

`financial_brain.forward_edge.index_forecast_adapter.execute_index_forecast_candidate` connects an issued 15-minute index forecast to the existing canonical paper strategy pipeline. It is a paper-only adapter; it has no broker order API.

## Routing gates

The adapter verifies the forecast journal row by reconstructing its canonical payload and checking its SHA-256 and deterministic forecast ID. The issue must be `ISSUED`, explicitly marked paper-eligible, and belong to the current `LIVE_PAPER` exchange session.

The issue must carry an observed option snapshot with the complete effective contract identity: venue, source, symbol, token, underlying index, expiry, strike, option right, lot size, venue-qualified instrument ID, source snapshot digest, quote event ID, and observation/availability clocks. The matching event must already be in the forward session journal, come from the same source and venue, match the contract and quote/depth values and hash, and have event/receipt dates on the session day. Fixture, replay, synthetic and backtest source labels are refused. The option side must agree with the dominant non-flat UP or DOWN forecast class.

The candidate must bind the forecast ID, payload hash, model hash, and a canonical manifest source row. The option-return distribution is a separate input from directional class probabilities: the adapter requires its forecasted return less the exact forecast-journal cost estimate to be positive, with probability of exceeding cost above 0.5. Existing frozen strategy eligibility, risk-model guard, session cost model, canonical decision manifest, OMS execution, accounting, and fill evidence checks still apply.

The route decision ID is deterministic: `index-option:{forecast_id}:{instrument_id}`. A refresh of the same issued forecast and contract must reuse this identity; a caller-supplied alternate ID is rejected before the strategy pipeline. This prevents duplicate submissions from replaying one forecast refresh. Later 15-minute issues have different forecast IDs and still require portfolio-level exposure limits to prevent unintended accumulation.

Each route also requires point-in-time cross-asset exposure evidence against the policy frozen in the session constraints. Required index, beta, sector, and configured look-through dimensions are checked against absolute-net, gross, total-gross, and unresolved-exposure limits. The risk evidence digest is added to the decision manifest and the verdict is stored in the immutable decision payload; cap breaches become `WITHHELD` decisions without OMS orders. See [index-cross-asset-risk-v1.md](index-cross-asset-risk-v1.md).

If any gate fails, the adapter raises `IndexForecastRouteError` before calling the canonical strategy pipeline. It does not create an order or position on an unqualified signal.

## Use

Call the adapter only after the forecast issue and its exact observed option quote have been persisted, the session has ingested the same quote event, and an independent option-value model has produced the matching net-return manifest. Supply the existing frozen strategy spec/eligibility and risk evidence; do not derive option value from UP/DOWN/FLAT probabilities alone.

## Evidence limitations

The route proves internal linkage and enforcement, not that an external observation tier claim is independently attested. A source name and content hash do not prove data licensing, independent clock custody, or that a provider snapshot was generated live. The prospective paper cohort and external timestamp/evidence attestation remain required before making forward-performance claims. No profitability or real-money readiness is implied.
