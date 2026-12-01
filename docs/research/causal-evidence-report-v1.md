# Causal evidence report contract

`financial_brain.research.causal_evidence_report` renders falsifiable mechanism hypotheses, measured associations, and identification designs as distinct evidence tiers. Each observed association carries cohort and source hashes, a sample count, method, effect interval, and known unresolved confounders. Identification designs record preregistration, assumptions, diagnostics, and independent review.

The report always sets `causal_claim_established`, `association_is_mechanism_proof`, `independent_review_is_causal_proof`, and `report_authorizes_trading` to false. A reviewed design is labeled `CAUSAL_DESIGN_REVIEWED_NOT_CAUSAL_PROOF`. This module does not authenticate caller-provided hashes, verify the underlying data, or decide whether assumptions and diagnostics are valid; those require custody-bound evidence and qualified independent review.
