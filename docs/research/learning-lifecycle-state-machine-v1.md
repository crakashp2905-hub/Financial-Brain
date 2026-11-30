# Event-sourced learning lifecycle v1

`learning.lifecycle.LearningLifecycle` persists one globally ordered, append-only SQLite event stream for a frozen research trial. Its intended path is exactly `HYPOTHESIS → REGISTERED → TRAINED → OOS_TESTED → SHADOW → FORWARD_CANDIDATE → REVIEWED → RETIRED`; a trial may also be retired early by an authorized reviewer, evaluator, or system-safety actor. Skips, backdated events, conflicting retries, mutation, and revival after retirement fail closed. `REVIEWED` requires a human reviewer and an approval receipt.

Each trial freezes hypothesis, family, sorted instrument universe, horizon, named dataset version and dataset SHA-256, explicit sorted feature set and feature-schema SHA-256, a content-addressed data/reward/protocol contract bundle, action space, reward definition, code, and cost-model hashes. The database uses WAL with FULL synchronous commits, immutable trial/event triggers, idempotent event IDs, and a global SHA-256 previous-event chain. `advance()` takes a SQLite `BEGIN IMMEDIATE` write lock before reading the current state and holds it through validation and append. This prevents two processes from both validating the same predecessor and recording competing next states. Trial creation uses the same transaction boundary for its immutable identity lookup and insert, so concurrent identical retries resolve to one commit and one idempotent no-op rather than exposing a uniqueness race. `verify()` replays the stream, checks every event/identity digest and validates lifecycle transitions.

## Verification

Eleven tests cover the full progression, restart and verification, ordered multi-trial chaining, concurrent competing advances and concurrent identical trial creation, transition/actor rejection, human approval, idempotency, immutable identities and explicit feature/dataset identity fields, timestamp ordering, and append-only storage. Ruff and mypy pass.

## Remaining integration gap

The existing `learning.policy_registry.PolicyRegistry` still maintains its own downstream promotion evidence statuses. This lifecycle is not yet the single source of truth integrated with that registry, experiment executor, research campaign, and paper books. The checklist item remains PARTIAL until those systems consume this event stream without duplicated lifecycle state. The ledger itself does not train, promote, or place trades.
