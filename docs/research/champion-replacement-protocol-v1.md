# Preregistered champion replacement protocol v1

`ChampionReplacementProtocol` freezes the champion, challenger family, complete session schedule, first eligible time, cost schedule, refusal-rule identity, superiority/non-inferiority mode and margin, expected block length, resample count, seed, minimum paired sessions, and confidence level. `ChampionReplacementProtocolStore` persists the canonical protocol in an append-only, hash-chained SQLite ledger and records a local registration timestamp. Registration at or after the first eligible session is rejected; a protocol ID cannot be reused with altered terms.

The champion/challenger comparator requires the durable store and exact protocol ID. It rejects parameters, cohort dates, cost schedule, or refusal-rule identities that differ from the registered record. Paired stationary-block resampling generates a one-sided familywise simultaneous lower bound for each challenger. A superiority protocol passes only when a lower bound exceeds its preregistered positive margin; a non-inferiority protocol passes only when a lower bound exceeds the negative of its preregistered margin. The report includes the protocol and receipt hashes, registration/eligibility timestamps, margin, confidence level, lower critical value, per-candidate bounds, and a non-authorizing status.

## Limits

The registration timestamp comes from a local process clock and is not independently attested. The protocol store does not authenticate who selected the margin, verify clock integrity, or implement the owner's separate release approval. The inference is conditional on the supplied paired return data and stationary-block bootstrap assumptions. A passing status is evaluation evidence only; `promotion_allowed` remains false.
