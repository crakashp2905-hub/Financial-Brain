# Observed option surface diagnostics v2

`build_option_surface` creates a deterministic, point-in-time diagnostic snapshot from supplied option quotes. Each usable CE/PE contract remains a separate point with its own IV, Greeks, quote provenance, observation/availability timestamps, and spread. The per-expiry summary reports the nearest-to-spot ATM IV and a 25-delta risk reversal only when both call and put quotes provide a delta within 0.10 of the target. Term structure is the change in those ATM IV estimates between adjacent expiries; it is not presented as an arbitrage test.

Open interest is optional. A quote contributes OI only when a non-negative integer and both observed/available timestamps are supplied, are ordered, are no later than `as_of`, and meet the freshness limit. Per-expiry call/put totals and PCR are emitted only when every eligible option side has OI. Missing or partial data produces explicit status and null metrics rather than an inferred number. Contract bid/ask quality and source hashes continue to gate inclusion.

## Limits

- The builder consumes an already assembled snapshot; it does not establish that a live Kite or other provider adapter populated every contract correctly.
- The Black-Scholes-Merton assumptions remain European, continuous-dividend and model-rate assumptions; Indian index and stock options can violate these assumptions, especially around exercise, dividends, settlement, and market frictions.
- The nearest listed strike is a practical ATM proxy, and 25-delta selection uses model Greeks. The 0.10 delta tolerance is a coverage rule, not a trading threshold.
- Adjacent-expiry ATM IV changes are descriptive. Calendar-spread arbitrage checks, forward-variance interpolation, quote-size weighting, surface smoothing, production-chain reconciliation and prospective predictive validation remain unimplemented.
- These outputs are analytics only. They do not identify a profitable options trade or validate execution economics.
