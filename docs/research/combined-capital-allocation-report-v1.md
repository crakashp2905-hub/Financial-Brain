# Combined capital-allocation report v1

## Contract

`financial_brain.portfolio.capital_allocation_report.build_capital_allocation_report`
builds a deterministic, hash-bound report from supplied per-desk capital, return, and
position records. It is a reporting contract; it does not fetch books, attest records, or
assert that every account or desk was supplied.

`capital_allocation_inputs_from_desk_audit` converts a checksum-valid
`fb.desk_account_audit.v1` report into the same allocation records. It refuses an
incomplete report, missing desk context, invalid report checksum, or unresolved positions.
The caller must still supply each desk's allocated-capital identity, return-basis hash, and
evidence class. This adapter prevents position/return re-entry drift; it does not authenticate
those caller declarations or make the resulting report an independently reconciled account
statement.

`python scripts/build_capital_allocation_report.py INPUT.json OUTPUT.json` validates the
strict `fb.capital_allocation_input.v1` JSON shape and writes the reproducible report. The
command refuses to overwrite the frozen input.

## Consolidation rules

- Only rows classified `OBSERVED_PAPER` enter observed-paper capital totals or exposure
  consolidation. Hypothetical and unverified rows remain visible in desk detail and are
  separately listed as excluded from combined exposure and return totals.
- Paper returns are grouped by exact ISO period bounds and return-basis SHA-256. Different
  periods or bases produce separate groups; they are never averaged or combined. Missing
  P&L, hypothetical, and unverified returns are excluded with a reason.
- Capital allocations have stable IDs. Repeated identical IDs are counted once; one ID
  with conflicting amounts fails closed. Within each return group, return records and
  capital allocations are likewise deduplicated by their IDs.
- Source-position IDs are globally stable. Exact repeated records are counted once across
  desks; conflicting key, exposure, source reference, or hash for the same ID fails closed.
  Distinct positions on the same exposure key remain distinct in gross exposure. Signed
  exposure nets by key; source gross values are summed. Unresolved gross positions are
  retained and deduplicated by stable ID.
- The report status is
  `DATA_SUPPLIED_REPORT_NOT_ACCOUNT_RECONCILED`; the report hash establishes local content
  integrity, not source authenticity or accounting reconciliation.

## Verification

`tests/test_capital_allocation_report.py` exercises comparable and incomparable periods,
return bases, hypothetical/unverified exclusions, duplicate and conflicting capital,
return and position IDs, signed-net/gross exposure behavior, unresolved positions, invalid
periods and source hashes, strict CLI schema validation, reproducible rendering, and
input-overwrite refusal.

## Remaining work

Connect the report to one authoritative reconciled portfolio snapshot and governed desk
returns, validate all-source completeness and real data entitlements, and independently
attest the source hashes and evidence classifications. Until then it must not be treated as
an actual consolidated account statement or evidence of profitability.
