# Proxy leakage audit v1

`audit_proxy_leakage` checks a feature use against the decision clock for three
high-risk mechanisms named in the feature program:

- **Constituent vintage:** flags revised membership and constituent source snapshots
  whose vintage is later than the decision.
- **Published events:** requires a publication clock, rejects information published or
  available after the decision, rejects a feature timestamp backdated before actual
  publication, and flags impossible source availability before publication.
- **Corporate-action adjustments:** requires an explicit raw/split-adjusted/total-return
  basis and, for adjusted series, action timing and source lineage; flags unavailable
  actions and declared future adjustment factors.

The result is `LEAKAGE`, `CLEAR`, or `INDETERMINATE`. Missing provenance is never called
clear. Findings retain stable reason codes for reports and tests.

## Limits

This is an evidence-record validator, not an automatic source-code/data lineage scanner.
It is not yet called from index breadth, event/fundamental feature builders, price-series
reconciliation, strategy manifests, or research/production gates. The caller must
truthfully supply timestamps and flags. End-to-end scans over historical datasets and
provider adapters are still required.
