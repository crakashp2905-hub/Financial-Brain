# Legacy intraday missing-exit reconciliation

`portfolio.legacy_open_trade_reconciliation` compares live-mode rows in the
legacy `paper_live.duckdb` `trades` table that lack either `exit_ts` or `exit_px`
with canonical `UNRESOLVED_POSITION` events in the matching intraday live
account. Both databases are opened read-only. The audit compares the exact
trade-ID set and each source-row SHA-256, validates canonical event payload
hashes, and reports aggregate counts plus hashes without emitting raw trade or
broker IDs.

The canonical receipt classifier distinguishes `OPEN_UNKNOWN`,
`LEDGER_INCOMPLETE`, and `CONFIRMED_CLOSED`. Only a complete, exact,
source-bound broker execution receipt set can confirm a close. Stale marks,
bar replays, and inferred prices never create exit fills. P&L release remains
blocked while any case is unknown or has incomplete receipts.

Run the current audit with:

```powershell
python scripts/audit_legacy_intraday_open_trades.py `
  --paper-db <path-to-paper_live.duckdb> `
  --canonical-ledger <path-to-canonical_portfolio.sqlite> `
  --output <sanitized-report.json>
```

Acceptance coverage is in `tests/test_legacy_open_trade_reconciliation.py` and
`tests/test_legacy_exit_adjudication.py`. The committed 2026-11-28 snapshot
records 1,514 live-mode trades spanning 2026-10-07 through 2026-11-27, 51
missing-exit rows, an exact 51/51 source identity and source-hash match, and 51
`OPEN_UNKNOWN` classifications. No broker receipt set was present, so no exit
was inferred and `pnl_release_authorized` remains false. This resolves the
missing-exit classification audit only; global source migration, opening
balances, other desk books, and portfolio-level P&L reconciliation remain
separate open requirements.

