# Paper economics evidence package v1

`export_economic_evidence_package` requires explicit datasets for raw session
equity, itemized cost/fee lines, all order/trade outcomes, rejected
opportunities, open-position marks, and dated data-source access/permission
records. Empty datasets are retained as explicit JSONL files. The exporter
checks daily gross P&L less itemized costs equals net P&L, net P&L plus external
flows reconciles the equity movement, and consecutive equity snapshots join.
It also checks timezone-aware mark/access timestamps, mark availability by the
valuation time, active permission periods, per-row source digests, unique IDs,
and explicit trade outcomes (including `UNKNOWN`).

Canonical JSONL and a domain manifest are placed inside the existing
deterministic evidence ZIP, which adds file-level SHA-256 checksums and a
reanalysis notebook. `verify_evidence_bundle` verifies archive integrity.

This exporter validates and packages caller-provided rows. It cannot prove that
the input contains every expected session, rejected opportunity, fee, position,
or data access record; nor does a syntactically valid source digest authenticate
custody. The paper session/accounting pipeline is not yet wired to populate the
package from its durable ledgers. Use a frozen source manifest and ledger query
adapter before treating the export as a complete economic record.
