# Financial episode terminal semantics v1

`learning.episode_terminal` distinguishes continuing episodes, scheduled close,
ruin, forced liquidation, and missing-data truncation. Ruin and forced
liquidation are terminal with no bootstrap. Net episode return is calculated
from starting equity to ending equity after costs, and lost-equity fraction is
retained in the receipt. Missing data is explicitly a truncation, preserves the
known return/loss, and cannot bootstrap without a valid successor observation.

`resolve_episode_boundary_from_runner_report` now consumes a hash-verified
ForwardSessionRunner close report and day-end reconciliation. It requires
reconciled cash, inventory and fees for completed outcomes; incomplete sessions
remain explicit missing-data truncations. `terminal_episode_return_target`
retains only fully observed terminal episode returns and rejects continuation
or truncation, so an early end cannot be silently converted into a terminal
training target.

The adapter does not execute liquidation. A forced-liquidation flag must still
come from an authoritative upstream risk/exit event; the current runner close
report does not yet attest that event automatically. This feature therefore
does not claim complete forced-liquidation event provenance or production
coverage.
