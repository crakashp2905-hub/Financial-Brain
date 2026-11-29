# Retraining selection-decision ledger v1

## Scope

`financial_brain.learning.retraining_decisions.RetrainingDecisionLedger` records every
scheduled or performance-triggered retraining request as a new policy-family selection
decision in a durable SQLite WAL ledger. The trigger kinds are stored separately and every
event is included in the append-only hash chain and selection counts.

## Trigger requirements

- Every row binds a unique selection ID, policy family, trigger reference, request time,
  eligible-data cutoff, dataset hash, training-protocol hash and trigger-evidence hash.
- Scheduled requests cannot carry performance metric/threshold fields. Their trigger
  reference identifies a schedule slot.
- Performance requests require a metric, comparator, threshold and evidence hash; the
  frozen metric must actually breach the recorded threshold. The alert reference cannot be
  counted twice within a policy family.
- Repeating the exact same selection ID and payload is idempotent and not counted twice.
  Conflicting payloads or reusing a trigger reference under another selection ID fail.
- SQLite `BEGIN IMMEDIATE`, FULL synchronous mode, append-only triggers, restart recovery
  and event-chain verification provide local durability and tamper detection.

## Remaining work

The ledger does not create schedules, monitor live performance, invoke a trainer, freeze a
champion, or register resulting candidate artifacts. Its trigger evidence and data hashes
are supplied by callers. Integration with the actual retraining workflow and global
selection-family/multiplicity accounting remains outstanding; this component alone does
not establish that no retraining selection was omitted.

## Verification

`tests/test_retraining_decisions.py` covers trigger separation/counting, idempotent retry,
trigger reuse, threshold and cutoff checks, conflict rejection, restart/hash-chain
verification, and append-only storage.
