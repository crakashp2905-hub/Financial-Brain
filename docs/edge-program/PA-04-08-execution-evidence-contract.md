# PA-04-08: execution evidence versus valuation

## Contract

A valuation mark is not an executable fill. A stale last-good quote, a mark-only
estimate, or another value explicitly labeled valuation-only must not enter the
canonical portfolio as a `FILL` or resolve an unresolved position. The legacy
intraday runner must preserve open positions when quotes are unavailable at the
flatten cutoff. P&L release remains blocked while unresolved positions remain.

## Implemented controls

- `portfolio.execution_evidence.is_execution_fill` is the shared classifier for
  canonical fills and legacy receipt adjudication. It excludes `MARK` and
  `UNRESOLVED_POSITION` events and explicitly stale/valuation-only labels.
- `PortfolioEvent.normalized` rejects canonical fills flagged as
  `valuation_only`, `valuation_estimate_only`, `stale_last_good`, or labeled
  `MARK_ONLY`, `STALE_LAST_GOOD`, `STALE_QUOTE`, or `VALUATION_ONLY`.
- `paper.derivatives_subledger.record_fill` uses the same shared quote-clock
  validator and rejects option quotes older than its fixed 30-second execution
  bound, even if the quote was available before the fill.
- `_resolved_legacy_event_ids` counts only events accepted by the shared fill
  classifier, so a marked estimate cannot close a legacy unresolved position.
- The existing `paper.intraday_runner` outage path retains open positions and
  reports `realized_pnl_released=false`; canonical `MARK` events do not change
  quantity, cash, or realized P&L.

## Verification

`python -m pytest tests/test_execution_evidence.py tests/test_derivatives_subledger.py tests/test_derivatives_portfolio_adapter.py tests/test_canonical_portfolio_ledger.py tests/test_legacy_exit_adjudication.py tests/test_phase5_intraday_runner.py -q --basetemp .pytest-pa0408-derivatives`
passes 73 tests in 240.41 seconds, including the outage-at-flatten and stale
option quote regressions.
Ruff and scoped mypy pass for the changed implementation.

## Remaining scope

This is a shared gate at canonical-ledger ingestion, legacy receipt
adjudication, and the standalone derivatives paper subledger, not yet a
universal gate at every other legacy/forward book, P&L report, and
reconciliation path. Those consumers still need explicit integration and
coverage before PA-04-08 can be COMPLETE. The classifier does not authenticate
broker receipts or prove a local simulation matches market execution.
