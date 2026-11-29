# Index forecast decision evidence v1

Checklist link: `FB-2421` (`docs/edge-program/Financial_Brain_Unified_Master_Checklist_v3_0.md`).

The existing append-only `forecasting.index_journal` now stores the decision evidence fields
required for a forecast-to-options paper decision: stable forecast and index identities, completed
bar cutoff, source timestamps, model/feature/config hashes, probabilities, an explicit option quote
snapshot, expected transaction cost, and paper-eligibility state with a refusal reason. A paper-
eligible row requires an issued forecast and a fresh, chronologically valid option quote with a
source snapshot hash and bid/ask/depth. Missing option observations are recorded explicitly and
cannot become paper eligible.

Opening a pre-contract journal adds the new columns without rewriting existing rows. Historical
rows receive `UNKNOWN_LEGACY` markers and remain paper ineligible; their clocks, costs, configs, and
quotes are not backfilled from unrelated data. Forecast IDs include index, session interval, model,
and strategy/config identity so two indices or configs cannot collide on the old date/interval/model
key.

The journal is still a persistence contract. It does not prove the runtime forecaster always writes
an event, establish data permissions, fetch or validate source quotes, or calibrate costs. FB-2421
therefore remains **PARTIAL** until the actual decision path is integrated and observed in a
reproducible eligible session.

Verification: 8 journal tests and 31 combined index-journal/forecast/market tests pass, with Ruff and
mypy. `docs/edge-program/FB-2421-index-forecast-event-evidence-acceptance-2026-11-29.json` records
the bounded acceptance evidence.
