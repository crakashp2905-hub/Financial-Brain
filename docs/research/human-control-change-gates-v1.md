# Human control-change gates v1

`authorize_control_change` requires a current exact-scope `Approval` for statistical-threshold changes, capital-cap changes, strategy-family changes, broker-flag changes, and protected-holdout access. The existing approval validator rejects software/non-human actors, expired or not-yet-valid receipts, wrong subjects, stale scope hashes, and unknown approval kinds. Protected holdout access reuses the existing `HOLDOUT_ACCESS` approval kind.

## Integration limitation

The gate is an authorization primitive; every configuration mutation endpoint and holdout reader must invoke it. The repository does not yet route every threshold, cap, family, broker flag, and holdout mutation through this function, so SL-03-10 remains PARTIAL. Deployment should use the durable signed approval receipt store where the control is exposed.
