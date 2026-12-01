# Agent role registry and disagreement policy v1

`DEFAULT_RESEARCH_ROLES` assigns the six research functions to distinct stable agent IDs: macro/market research, data audit, statistical review, execution engineering, risk criticism, and experiment registration. `RoleRegistry` requires all roles exactly once and prevents one identity from holding multiple roles. Every registry entry explicitly lacks physical-order authority. These are application-level identities; deployment does not yet attest that separate processes, people, or credentials enforce the separation.

`resolve_disagreement()` accepts one typed opinion per specialist on a shared input digest. Different frozen inputs or a safety veto force `HOLD`; abstention or conflicting stances require `HUMAN_REVIEW`. Unanimous stance returns `RESEARCH_ONLY`, never trade authorization. Market-data hashes already included in the frozen decision input are subtracted from the evidence increment, so five agreeing agents contribute zero new empirical evidence when they add no new market data.

This helper is not yet wired into the live/paper decision coordinator. It cannot authenticate that a market-data digest represents genuinely new or licensed source data, nor can it replace human approval or independent statistical validation.
