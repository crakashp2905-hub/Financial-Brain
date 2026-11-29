# Point-in-time disclosure availability features v1

`build_event_availability` accepts source-hashed `SourceEvent` records with an issuer identity, a typed disclosure family, the source publication/known-at timestamp, and the earliest timestamp the record is admitted to the research system. It emits per-family event counts and presence flags over explicit calendar-day windows, the latest known event age, revision counts, and source lineage. An event contributes only when both publication and availability are no later than the decision clock. Revisions remain separate records and carry `revision_of`; the builder does not overwrite the prior observation.

## Source mapping contract

| Family | Existing repo source/time | Adapter still required |
| --- | --- | --- |
| NSE filing | `announcements.published_at` | Stable filing IDs and an independently captured receipt/availability clock for every backfill/live row |
| BSE announcement | BSE announcement archive and exchange dissemination timestamp | Normalize the source table, its revision/rebroadcast semantics, and source receipt clock |
| Results | `financial_results.filed_at` | Preserve as-reported revisions as separate events and bind exact source filing hash |
| Shareholding | `shareholding_filings.known_at` | Preserve broadcast/submission known-at and filing revision IDs in an event adapter |
| Financial-statement revision | New `financial_results` filing for an already observed period | Derive `revision_of` to the prior filing without replacing its originally known values |

The generic feature contract refuses records whose available timestamp precedes the source publication/known-at timestamp. A delayed receipt is conservative: it enters the feature only at receipt. A backfilled row without an observed availability clock must not be passed off as historically available merely because its business date exists.

## Limits

This package adds a normalized event contract and as-of calculator, not ingestion adapters or `FeatureSnapshot`/ForwardSessionRunner integration. The repository's current event features focus mainly on corporate announcements; source-level availability clocks are not uniformly persisted across NSE/BSE filings, result filings, shareholding and revisions. The implementation uses calendar-day windows, not trading-session windows, and does not infer market-hours/holiday first-tradable sessions, event materiality, direction, or predictive alpha. These are descriptive research features pending source-by-source coverage, no-lookahead replay and prospective validation.
