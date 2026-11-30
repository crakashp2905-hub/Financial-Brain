# Prospective policy cohort freeze v2

`learning.policy_freeze.PolicySessionFreeze` binds each session to an explicit cohort, policy ID and immutable policy-artifact digest, state/reward definitions, feature-logic digest, decision-clock digest, and the first eligible session start. `PolicyFreezeStore.freeze()` writes a locally timestamped receipt and rejects a freeze at or after the first eligible session. Additional sessions in one cohort must repeat the exact same policy, artifact, feature logic, reward, decision clock, and cohort-start identity. `assert_unchanged()` must be called at evaluation time with the current identities; any difference fails closed.

The SQLite upgrade adds nullable v2 columns to existing databases. V1 records retain hash verification for audit continuity, but `assert_unchanged()` rejects them because they lack explicit cohort, feature-logic, decision-clock, and freeze-time evidence. New records are individually content-addressed and protected by immutable-row triggers. `verify()` checks each record digest, pre-session timing, and cross-session cohort consistency.

## Limits

This module supplies durable cohort freeze records and an explicit runtime assertion API. It does not currently wire the assertion into every strategy/paper decision path, resolve the champion from an authoritative registry, or provide an independently attested clock. Until those integrations are in place, the checklist item remains PARTIAL; a valid freeze record alone does not prove that a strategy actually used the frozen policy.
