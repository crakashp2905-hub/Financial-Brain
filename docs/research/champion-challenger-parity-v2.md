# Champion/challenger input-parity contract v2

Each `CostedPnl` row now carries SHA-256 identities for its source ledger, cost schedule, market snapshot, and refusal-rule configuration. `compare_champion_to_frozen_family()` requires the champion and every challenger to carry the same market-snapshot digest for each session, the same refusal-rule digest per session and across the cohort, one common cost schedule across all strategies and sessions, equal allocated capital per session, and the complete frozen challenger family on every expected session.

The report exposes the market-snapshot digest associated with each session plus the cohort refusal-rule and cost-schedule digests. The report hash binds these identities with paired after-cost return series and the family-wise inference result.

## Limits

The comparator validates identity consistency, not the truth or custody of the underlying snapshot, cost schedule, or refusal-rule hashes. A trusted data/evaluation runner must compute and attest those digests from the actual inputs. This contract does not prove superior returns, capacity, or promotion eligibility.
