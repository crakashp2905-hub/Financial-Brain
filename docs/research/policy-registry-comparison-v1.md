# Policy registry comparison v1

`fb registry compare` joins two immutable policy artifacts in the append-only policy registry to a strict frozen paired-session input. It verifies the registry chain, confirms both artifacts bind the canonical comparison protocol digest, retains cash days as zero returns, and records unresolved sessions without inventing outcomes. For resolved pairs it reports mean after-cost net-return scores, the paired delta, and a deterministic stationary-block-bootstrap percentile interval.

The report includes policy artifact hashes, current registry statuses and event histories, protocol and input hashes, per-session returns, outcomes, source and market snapshot hashes, comparison parameters, and a report hash. It is descriptive evidence only: there is no multiple-comparison adjustment, owner release approval, policy promotion, or trading authorization.

## Command

```text
fb registry compare --registry PATH --comparison comparison.json --output report.json
```

The input file must have schema `fb.policy-comparison-input.v1` and exactly these top-level keys: `schema`, `champion_id`, `challenger_id`, `protocol`, and `sessions`. `protocol` contains `expected_sessions` (chronological ISO dates), `cost_schedule_sha256`, `refusal_rules_sha256`, `expected_block_length`, `resamples` (at least 200), `seed`, `minimum_sessions`, and `confidence_level`. The canonical SHA-256 of this protocol object must equal the `evaluation_protocol_sha256` in both registered artifacts.

Every frozen session has one shared `market_snapshot_sha256` and `champion` and `challenger` records, each containing `outcome`, `net_return`, and `source_sha256`. Outcomes are `CLOSED`, `CASH` (exact zero return), or `UNRESOLVED` (return must be null). Every expected session must be present in order. Confidence intervals are withheld when fewer than two paired sessions exist or the frozen block length exceeds the resolved paired count; `minimum_sessions_met` separately reports the preregistered sample-size gate.

## Limits

This command verifies content hashes and registry immutability, not the truth or external custody of supplied session source records. It does not independently prove fill accounting, cost completeness, market-data rights, protocol timestamp attestation, or global multiplicity control. The report must not be presented as evidence of a profitable or deployable strategy without those controls and prospective validation.
