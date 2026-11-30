# Delayed feedback queue v1

`DelayedFeedbackQueue` is a local durable state machine for delayed bandit labels.
It binds each decision to a frozen `RewardHorizonSpec`, decision receipt hash, and
arm. A settlement is accepted only after both the declared elapsed-unit count and
minimum wall-clock delay, and only when its resolution event matches the frozen
contract. An early, mismatched, or unknown outcome cannot update an arm score.

SQLite transactions append the settlement, one score-update row, aggregate score,
and hash-chained event atomically. Decision, settlement, event, and score-update
history tables reject updates and deletes. Replaying the identical settlement ID
and payload is idempotent; conflicting reuse fails. A second settlement ID for the
same decision is rejected by the unique decision constraint. `verify()` checks the
event chain, decision/event links, settlement digests, and recomputed score aggregates.

This is a library component, not yet the production paper-learning path. It does
not establish exchange sessions itself and must receive elapsed units and resolution
events from an authoritative exchange calendar and reconciled portfolio/book close.
`ContextualOptionBandit` can now receive this queue and persist eligible decision
receipts and baseline/prospective option rewards through it. Its feature matrices and
in-memory decision contexts are still not restored from the queue, and the production
paper runner does not yet configure the queue. The event name passed by that adapter
is a contract label, not proof of an authoritative exchange close. These integration
requirements keep checklist item SL-11-07 PARTIAL.

Focused acceptance evidence is recorded in
`docs/edge-program/SL-11-07-delayed-feedback-acceptance-2026-11-30.json`.
