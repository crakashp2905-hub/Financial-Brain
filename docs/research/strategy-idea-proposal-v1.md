# Strategy idea proposal v1

`IdeaProposal` is the typed idea-stage record attached to a candidate before protected preregistration. It captures the primary DSL hypothesis, mechanism, anticipated return source category, each raw feature's source/frequency/availability status/clock/expected lag/staleness, capacity notional and participation estimate with basis/source hash, relevant research desk, and a cost-aware falsification plan with a predeclared metric, comparator, threshold, sample floor and evaluation protocol hash.

Validation requires the proposal's primary hypothesis, mechanism, return category and falsifier to agree with the DSL. Every raw input used by the candidate must have an availability declaration, and capacity horizon must match the DSL horizon. The append-only research manifest stores and hashes the validated proposal before protected backtest authorization.

Availability and capacity are claims made by the proposer and referenced source catalogues. A proposal can explicitly say a feature is unverified or unavailable; the separate hypothesis testability audit determines whether required data actually exists. Neither proposal completion nor a capacity estimate is evidence of profitability or deployable liquidity.
