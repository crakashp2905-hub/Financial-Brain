# Chronological replay buffer v1

`build_chronological_replay()` groups immutable transitions by full
`EpisodeKey`, then emits fixed-size contiguous windows in decision-time order.
Windows never cross episode/account/session/strategy boundaries. Adjacent rows
must have strictly increasing decision clocks, a state link where the previous
next state equals the next current state, and the successor state must have been
available before the following decision. Terminal rows cannot continue into a
later episode decision.

Every row must have a matching eligible rights/quote receipt and a resolved
reward matured by the frozen dataset cutoff. Fixture and synthetic stress rows
are refused. `stride` controls overlap; it does not shuffle. The replay manifest
binds the source transition/eligibility hashes and ordered window hashes, and
reports `shuffle_applied=false`.

This provides a sequential replay buffer, not a train/test splitter. Time,
account/session event group splits and reward embargo remain separate checklist
requirements under SL-12-12. Contract tests use fixtures and do not establish
empirical policy performance.
