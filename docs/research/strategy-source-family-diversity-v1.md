# Strategy source-family diversity v1

Strategy proposals now use a canonical, fail-closed source-family vocabulary. Research batches can be gated until all eight families requested by SL-09-05 are represented: price/volume, filings, financial fundamentals, momentum, liquidity, options microstructure, ETF premiums, and corporate actions. Aliases are normalized to a single family so spelling differences cannot create artificial diversity.

The code inventory is in `src/financial_brain/research/strategy_source_families.py`. It points to existing implementation files and records a material evidence limit for each family. The inventory is about code support, not an assertion that a local dataset is complete, licensed, fresh, point-in-time safe, or available in every evaluation. Momentum is explicitly identified as a derived signal from price history rather than an independent raw feed.

`validate_idea_proposal` rejects unknown source labels. `require_diverse_source_families` rejects a proposal batch that does not span the full taxonomy, while `assess_source_family_coverage` produces deterministic counts and missing-family reports. The contract is reusable by candidate generation and research orchestration; it does not itself create or claim strategies for unavailable data.

Run `pytest -q tests/test_strategy_source_families.py tests/test_strategy_idea_proposal.py tests/test_strategy_baselines.py` to verify inventory references, alias normalization, unknown-source rejection, and the complete-batch gate.

| Family | Implemented code reference | Main evidence limit |
| --- | --- | --- |
| Price/volume | `features/indicators.py`, `features/prices.py` | Historical row availability clocks are not universal. |
| Filings | `ingest/integrated_filing.py`, `research/retrieval.py` | Filing coverage and publication-time audits are source-specific. |
| Financial fundamentals | `ingest/xbrl_results.py`, `features/fundamentals_pit.py` | Field completeness and restatement coverage vary. |
| Momentum | `features/indicators.py`, `features/technical.py` | Derived from the price family, not an independent raw feed. |
| Liquidity | `features/etf_liquidity.py`, `ingest/quote_archive.py` | Quote/depth and receipt-time coverage vary. |
| Options microstructure | `ingest/options_quotes.py`, `forward_edge/option_depth_curve.py` | Historical contract and depth coverage is incomplete. |
| ETF premiums | `features/etf_pricing.py`, `features/etf_valuation.py` | Synchronized NAV and market quote history is not guaranteed. |
| Corporate actions | `ingest/corpact_feed.py`, `features/event_availability.py` | As-known reconstruction must be verified per event. |

