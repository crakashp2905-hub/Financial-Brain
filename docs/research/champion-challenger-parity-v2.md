# Champion/challenger input-parity contract v2

Each `CostedPnl` row now carries SHA-256 identities for its source ledger, cost schedule, market snapshot, and refusal-rule configuration. `compare_champion_to_frozen_family()` requires the champion and every challenger to carry the same market-snapshot digest for each session, the same refusal-rule digest per session and across the cohort, one common cost schedule across all strategies and sessions, equal allocated capital per session, and the complete frozen challenger family on every expected session.

Each strategy row declares its position outcome as `CLOSED`, `CASH`, `MARKED_OPEN`, or `UNRESOLVED`. Cash sessions carry explicit zero P&L and remain in the paired denominator. Marked-open positions require a mark-source digest and include their explicit after-cost marked return. Unresolved outcomes cannot carry numeric P&L; the report keeps them in the expected-session denominator, counts them by strategy, identifies affected sessions, and excludes those sessions from paired inference. Any unresolved position changes the report to `INCOMPLETE_UNRESOLVED_POSITIONS` and promotion stays disabled. Statistical results over remaining paired sessions are diagnostic only when this status is present.

The report exposes the market-snapshot digest associated with each session plus position statuses/mark digests, cash and unresolved counts, cohort refusal-rule and cost-schedule digests. The report hash binds these identities with paired after-cost return series and the family-wise inference result.

## Limits

The comparator validates identity consistency, not the truth or custody of the underlying snapshot, cost schedule, refusal-rule, or position-mark hashes. A trusted data/evaluation runner must compute and attest those digests from the actual inputs. Unresolved sessions are retained and block a complete-result status, but their numeric outcomes remain unknown rather than fabricated. This contract does not prove superior returns, capacity, or promotion eligibility.
