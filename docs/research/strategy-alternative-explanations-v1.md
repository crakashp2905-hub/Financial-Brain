# Candidate alternatives and corporate-action price audit v1

Every candidate plan must record falsifiable rival explanations and include both `CORPORATE_ACTION` and `ADJUSTED_PRICE_ARTIFACT`. Supported categories also cover survivorship, publication lag/lookahead, liquidity/capacity, costs, market regime, and multiple testing. A tested explanation requires hash-bound evidence; `REJECTED_BY_EVIDENCE` and `SUPPORTED_BY_EVIDENCE` require at least three observations. `UNTESTED` cannot be presented as evidence.

`CorporateActionPriceAudit` binds the instrument universe, raw prices, adjusted prices, action feed, and a single point-in-time cutoff. It is complete only when every required check is present and passes:

- announcement and publication clocks;
- effective-date alignment;
- point-in-time adjustment factors;
- raw-to-adjusted price reconciliation;
- split and bonus ratios;
- dividend treatment;
- rights issue treatment;
- symbol and instrument identity;
- duplicate, conflicting, or missing events;
- delisting, suspension, and survivorship coverage.

Each check carries an evidence hash, observed coverage count, cutoff, and source-availability time. Evidence arriving after the cutoff is rejected. An `UNKNOWN` or `FAIL` check prevents the audit from passing. This contract provides a reproducible checklist and does not assert that external action feeds or adjusted series are complete absent their attached evidence.

Run `pytest -q tests/test_strategy_alternative_explanations.py` to verify required alternatives, evidence thresholds, checklist coverage, audit outcome behavior, and cutoff enforcement.
