# Offline-RL seeded period protocol v1

`learning.offline_rl_seeded_periods` freezes at least two algorithm identities,
independent seeds, and distinct period/data-hash identities before results are
aggregated. Each algorithm × seed × period cell must be recorded, including
failed runs with reasons. Period utility is summarized across all planned
seeds; if any seed fails, that period is withheld. The conservative summary
reports the worst period mean and cross-period range, so a single bull or bear
period cannot be used as the sole basis for selection.

This is a result protocol, not a trainer or data-split authenticator. The
caller-provided period hashes are not independently verified as chronological,
non-overlapping, or leakage-free. No actual market-data experiment or
profitability claim is included, and summaries cannot authorize deployment.
