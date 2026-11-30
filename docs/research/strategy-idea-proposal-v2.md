# Strategy idea proposal v2

`IdeaProposal` is an idea-stage record registered before protected evaluation. In addition to the fields in v1, it hashes the self-generated DSL candidate and any literature notes used to form the idea. Every such material is serialized with the fixed role `PROPOSAL_ONLY`; the proposal explicitly says it does not provide return evidence.

The self-generated candidate hash must match the canonical DSL. A literature note requires a citation and content hash. The append-only candidate manifest stores the complete, hashed proposal before a protected backtest permit is issued. Persisted-manifest validation rejects a proposal-material role or return-evidence declaration that crosses this boundary.

Candidate generations and literature findings can motivate a hypothesis; they cannot establish that a return exists, validate a mechanism, predict future profitability, or stand in for point-in-time data and separately authorized empirical evaluation. Proposal material is not accepted as a return-series, performance result, or market-data availability artifact. Empirical evidence must come from the separate protected evaluation and its source/time/cost controls.

This provenance boundary is a local application contract. It is not external immutable custody and does not establish the truth of cited literature, the authenticity of its hash, or profitability.
