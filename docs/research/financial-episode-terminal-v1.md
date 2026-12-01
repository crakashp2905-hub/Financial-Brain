# Financial episode terminal semantics v1

`learning.episode_terminal` distinguishes continuing episodes, scheduled close,
ruin, forced liquidation, and missing-data truncation. Ruin and forced
liquidation are terminal with no bootstrap. Net episode return is calculated
from starting equity to ending equity after costs, and lost-equity fraction is
retained in the receipt. Missing data is an explicit truncation and cannot
bootstrap through an absent successor observation.

`ForwardSessionRunner.close_session` derives a forced-liquidation event only
when the durable session records all of the following: a `CLOSE_POSITION`
decision naming `FORCED_LIQUIDATION`, an allowed risk verdict with the same
reason and policy digest, one matching SELL intent, its fully filled paper
receipt and terminal order event, a source quote for the same instrument, and
flat reconciled inventory. The event binds the stored decision, verdict, intent,
fill receipt, and quote hashes. Partial fills and unresolved inventory do not
produce a terminal liquidation event.

`resolve_episode_boundary_from_runner_report` verifies the close-report,
accounting reconciliation, liquidation-event digest, and flat position. The
caller cannot set a Boolean to classify a liquidation; it must be present in
the runner report. Complete outcomes require reconciled cash, inventory, and
fees. Incomplete sessions remain missing-data truncations, and
`terminal_episode_return_target` rejects them and continuing episodes.

This is a hash-bound local paper-runner contract. It does not prove the external
identity or authorization of the risk-policy publisher, live execution, or
profitability. Trusted policy signing and prospective evidence remain separate
requirements.
