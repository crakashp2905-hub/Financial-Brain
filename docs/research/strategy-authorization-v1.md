# Paper hypothesis authorization v1

`financial_brain.research.strategy_authorization` produces a hash-bound authorization receipt for a candidate paper intent. It does not submit, route, or authorize a broker order.

A market grant binds a paper-only scope, market, venues, instrument classes and optional instrument IDs, allowed exposure hypotheses/actions, source evidence hash, author, and effective dates. A separate paper action mask bounds market/venues/classes/actions, call/put rights, notional, and units. The candidate's typed strategy grammar is checked as a third independent boundary.

Supported hypotheses are long, short, cash, hedge, long call, and long put. Options may only use explicit long-option open/close actions, require an authorized CALL/PUT contract right, and reject short-option actions. Cash/no-trade intents carry zero size. Hedge receipts require and hash the hedge reference. Expired grants, out-of-scope instruments, mismatched grammar actions, and sizes over the configured limits fail closed.

The receipt binds grammar and semantic-trial hashes, authorization and mask hashes, instrument/action/hypothesis, option right, hedge reference, sizing, venue, market, and decision date. This is a local integrity receipt, not an independent timestamp, external signature, legal permission, regulatory determination, entitlement proof, or live-trading control. Operators must provide market-specific evidence and limits; this module contains no default market authorization or fee/risk assumptions.
