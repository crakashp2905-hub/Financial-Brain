# Policy session freeze v1

`PolicyFreezeStore` records a durable snapshot for a policy session: policy ID, policy-artifact/weights digest, state-definition digest, reward-definition digest, and aware session-start time. The record is immutable in SQLite, retrying the identical snapshot is idempotent, and conflicting reuse of a session ID fails closed. `assert_unchanged` compares the runtime policy identity to the pinned snapshot and rejects a change before evaluation.

## Integration limitation

This provides the freeze primitive and validation API; the current paper session runner and deployed-policy loader do not yet open a freeze window and call `assert_unchanged` for every session event. It therefore does not yet prove runtime enforcement for deployed policies. SL-03-08 remains PARTIAL until those adapters are wired.
