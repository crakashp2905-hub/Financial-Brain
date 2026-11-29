# Feature temporal-use contract v1

`TemporalFeatureUse` is a small fail-closed gate for a feature consumed by a trading
decision. It checks timezone-aware observation, availability and decision clocks;
maximum feature age; source and decision session identity; optional completed-session
close evidence; and derivative expiry. A forward-filled derivative feature must carry
an explicit expiry and is rejected at or after expiry. The result is a compact evidence
record suitable for attaching to a feature-use audit.

`SAME_SESSION` is the default and rejects prior-session values. A caller may choose
`COMPLETED_SESSION` only when it supplies the source close timestamp and the feature
was observed no earlier than that close and was available by the decision time. The
caller remains responsible for exchange calendars, correct timestamps, feature-specific
freshness thresholds, and using this validator at every model/strategy boundary.

## Limits

This contract is not yet wired into all feature builders, option quote caches, replay,
or `ForwardSessionRunner`. Existing code therefore does not yet inherit these checks
automatically. Calendar-aware session identity, end-to-end boundary-leakage auditing,
and production coverage evidence remain required before this requirement can be
considered complete.
