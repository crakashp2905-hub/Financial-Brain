# Instrument eligibility journal v1

`InstrumentEligibilityRecord` binds one strategy/instrument assessment to a session,
observed/available/decision timestamps, input hash, eligibility result, and explicit
reason codes. An excluded instrument cannot be recorded without reasons; an eligible
instrument cannot carry exclusion reasons. `record_from_data_gate` adapts the current
market-data gate result into this stable record.

`EligibilityJournal` stores records in append-only SQLite with WAL and full synchronous
durability. Duplicate retries are idempotent when content matches; conflicting reuse
of a record ID fails. As-of reads preserve the full historical decision stream and can
derive latest eligibility by instrument. Summaries retain no-trade counts and reason
frequencies so research can study missed opportunities rather than silently dropping
excluded symbols.

## Limits

The journal is not wired into `ForwardSessionRunner`, every strategy's risk/market gate,
or feature-learning datasets. A complete market-wide denominator, cadence policy and
coverage/reconciliation audit must be supplied by the caller. Persisting exclusions
does not itself prove that the recorded eligible/excluded universe is complete.
