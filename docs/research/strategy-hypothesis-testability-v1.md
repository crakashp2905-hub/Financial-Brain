# Hypothesis testability audit v1

A `HypothesisTestabilitySpec` declares the primary hypothesis, market, required source families/fields/frequencies, observation window, minimum coverage, and whether a natural experiment is essential. The audit consumes a source-hashed dataset manifest plus explicit market-data and experiment evidence.

The result is `NOT_TESTABLE` whenever a required asset is missing, lacks fields/frequency/period/coverage, lacks point-in-time verification, or when a required natural experiment is absent or fails its declared event-count, assignment, balance or exclusion checks. Reason codes are machine-readable and retain the exact gaps. `TESTABLE` means the declared evidence can support a proposed test; it is not a result or a claim that the hypothesis is true.

The protected candidate manifest stores the audit and verifies its hash. A protected backtest permit is refused unless the primary hypothesis audit is `TESTABLE`; non-testable hypotheses remain recorded with their reason codes for research planning. The audit's source hashes are supplied by the caller and are not independently authenticated by this module.
