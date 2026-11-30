# Chronological group-aware trajectory split and embargo v1

`split_trajectories()` applies frozen, ordered train/validation/test decision
windows to rights-cleared, mature immutable transitions. The default correlated
group is exchange `session_id`, which keeps all accounts/instruments in that
market session together. Callers can supply a broader frozen event-group ID per
decision to connect related sessions/accounts.

Each event group is assigned to its latest applicable split. Earlier rows from
that group are purged, so a correlated event cannot appear in both training and
holdout. Training rewards must mature strictly before validation start minus the
declared embargo; validation rewards must mature strictly before test start minus
the same embargo. Rows in time gaps or outside the evaluation horizon are
purged. The output includes split rows, purged-row reasons, group assignments,
and a content-addressed manifest.

The caller-provided group mapping must reflect the actual dependence structure;
the default session grouping cannot discover multi-session/account links by
itself. The split contract does not establish strategy performance. Contract
tests verify boundaries, group isolation, and overlap purging.
