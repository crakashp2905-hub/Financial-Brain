# Regime and calendar-block profit comparison v1

`evaluate_regime_calendar_performance` evaluates one net-of-cost return per date
against an immutable policy containing the exact session calendar, expected
regimes, regime-classifier hash, and calendar-block boundaries. The policy must
be frozen before the first eligible session. It reports compound return and
sample support by regime and non-overlapping calendar block, along with the
share of positive P&L produced by the largest session and block.

Missing or extra sessions and labels from another classifier are rejected.
Underpowered regimes or too few blocks return `INSUFFICIENT_EVIDENCE`; a
nonpositive total return, nonpositive regime, or excessive day/block
concentration cannot receive the distributed-profit label. All outcomes remain
descriptive and `promotion_authorized` is always false.

The evaluator validates caller-supplied source hashes but does not authenticate
them, rebuild returns from paper fills, prove that the regime labels were
available at decision time, or establish that the supplied session calendar is
complete. Those ledger, custody, and point-in-time integrations remain required
before this result can support a profit claim.
