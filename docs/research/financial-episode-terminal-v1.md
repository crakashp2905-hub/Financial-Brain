# Financial episode terminal semantics v1

`learning.episode_terminal` distinguishes continuing episodes, scheduled close,
ruin, forced liquidation, and missing-data truncation. Ruin and forced
liquidation are terminal with no bootstrap. Net episode return is calculated
from starting equity to ending equity after costs, and lost-equity fraction is
retained in the receipt. Missing data is explicitly a truncation, preserves the
known return/loss, and cannot bootstrap without a valid successor observation.

The resolver does not execute liquidation, source portfolio equity, reconcile
fees, or decide whether an observed data outage caused the missing outcome. It
is not connected to the paper environment, which must provide authoritative
after-cost equity and event provenance.
