# Instrument identity and time contracts

This note documents the instrument-kernel guarantees implemented in the current repository. It describes software behavior; it does not attest to external exchange, identifier, holiday-calendar, or market-data provider completeness.

## FB-0101 — Canonical instrument identity

`InstrumentId` normalizes and records asset class, market, exchange, symbol, ISIN, provider token, effective start/end dates, and underlying lineage. Its stable key includes the identity fields. `InstrumentMaster.resolve` selects the unique listing version effective on the requested date, and overlapping active identity ranges are rejected. Instruments outside their identity window are not tradable.

Evidence: `src/financial_brain/kernel/instruments.py`; `tests/test_kernel_instruments.py`; `tests/test_forward_edge_registry.py`.

## FB-0102 — Independent asset class and desk

Asset class and desk are separate enums. The v3.0 asset classes are EQUITY, ETF, OPTION, and MUTUAL_FUND; desks are SWING, INTRADAY, OPTIONS, ETF, and MUTUAL_FUND. Compatibility is explicit, so ETF instruments can be assigned to SWING or INTRADAY without conflating instrument type and workflow.

Evidence: `src/financial_brain/kernel/instruments.py`; `tests/test_kernel_instruments.py`.

## FB-0104 — Source-bounded trading clocks

`TradingClock` treats exchange sessions, scheme business dates, bank settlement dates, and observed NAV publication timestamps as separate clocks in Asia/Kolkata. A business calendar carries a source hash, bounded coverage, and sourced open dates. The system does not infer holidays, generic NAV cutoffs, or publication times. Missing, stale, duplicate, pre-business-date, or unsourced NAV publication facts fail closed.

Evidence: `src/financial_brain/kernel/trading_clock.py`; `tests/test_kernel_trading_clock.py`; `tests/test_forward_edge_venue_calendar.py`.

## FB-0105 — Market-event provenance clocks

A market event keeps source/event time, exchange time when supplied, local receipt time, strategy-availability time, publication time when supplied, and later ingestion time as distinct values. Kite quote normalization preserves provider timestamps and injects receipt/availability clocks. Quote archive and forward runner persist ingestion provenance separately. Missing optional source, exchange, or publication times remain absent rather than being fabricated; round-trip and reopen tests cover persistence and stable hashes.

Evidence: `src/financial_brain/forward_edge/market_events.py`; `src/financial_brain/providers/kite_stream.py`; `src/financial_brain/forward_edge/quote_archive.py`; `src/financial_brain/forward_edge/session_runner.py`; focused event, archive, and runner tests.

## FB-0107 — Effective-dated instrument lifecycle

Instrument status transitions are effective-dated. The model represents LISTED, SUSPENDED, HALTED, DELISTED, MATURED, CLOSED_FOR_PURCHASE, CLOSED_FOR_REDEMPTION, and RESTRICTED, with legacy ACTIVE/EXPIRED compatibility. Duplicate transition dates are rejected. Generic tradability fails closed for non-listed states and returns a specific reason.

Evidence: `src/financial_brain/kernel/instruments.py`; `tests/test_kernel_architecture.py`; `tests/test_kernel_instruments.py`; `tests/test_forward_edge_registry.py`.

## FB-0110 — Semantic lineage and lookahead protection

Underlying lineage is part of canonical identity. Unknown identities and overlapping active ticker versions are rejected. Instrument history carries source hashes and publication visibility; events published after the decision time are not eligible, preventing future-published identity facts from entering a historical decision.

Evidence: `src/financial_brain/kernel/instruments.py`; `src/financial_brain/kernel/instrument_history.py`; `src/financial_brain/forward_edge/market_events.py`; integrity and history tests.

## Verification scope and limitations

Focused pytest suites, Ruff, mypy, and the dependency-graph freshness check are recorded in the per-item hashed acceptance snapshots in `docs/edge-program/`. These checks establish repository behavior for tested inputs. They do not establish that any provider's instrument master, calendar, timestamp accuracy, or data rights are complete.

