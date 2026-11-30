# Selection timing, factor exposure, and cost attribution v1

`attribute_selection_uplift()` creates a predeclared paired bridge for a frozen
selector and matched control over the same quote-backed forward sessions. It
requires separate policy receipts, point-in-time market and factor returns,
policy market/factor betas, explicit costs, source-event hashes, a factor
manifest, and a cost schedule. Missing sessions, historical/synthetic outcomes,
unfrozen policies, invalid timestamps, or incomplete receipts are rejected.

For each session, the component bridge is:

```
net selector-control uplift
  = alpha-intercept difference (selection timing)
  + market/factor beta difference x realized frozen factor returns
  + control costs - selector costs
  + explicit timing/exposure interaction
  + unexplained residual
```

The current additive model defines the interaction component as zero and exposes
the residual explicitly. This prevents an unsupported interaction from being
silently called timing alpha. A deterministic circular session-block bootstrap
reports trial-budget and component-count adjusted intervals. The report is
diagnostic only and cannot authorize promotion or physical execution.

The estimand depends on the supplied point-in-time factor model and benchmark
universe. It does not establish causal selection value or guarantee attribution
stability under alternate factor manifests. Production runner integration and
actual prospective trial evidence remain outstanding, so SL-11-18 remains
PARTIAL.
