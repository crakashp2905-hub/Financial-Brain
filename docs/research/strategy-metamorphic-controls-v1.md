# Strategy metamorphic and noise controls v1

`tests/test_strategy_metamorphic.py` protects the bounded strategy interpreter with deterministic synthetic controls. These checks validate implementation behavior; they are not evidence of a profitable strategy or an independent statistical evaluation.

The suite verifies:

- Upward and downward threshold crossings fire only at the transition, not on every bar that remains beyond the threshold.
- Mutating values strictly after an as-of cutoff leaves the cutoff result unchanged when those rows are excluded; passing future-available rows directly is rejected.
- Reversed timestamp order fails instead of being silently sorted or accepted.
- Renaming the candidate, feature, and hypothesis labels while preserving the graph does not alter the signal, proposed action, or transformed numeric value.
- A one-bar lag is invariant to mutation of the current bar.
- A fixed-seed synthetic null produces no material signal/outcome association after label shuffling or independent random sign flips.

The randomization smoke test uses 4,096 independent synthetic observations and a fixed seed so the assertion is reproducible. It is deliberately not a p-value, confidence interval, strategy benchmark, or replacement for prospective market data, pre-registration, multiplicity correction, or dependence-robust inference.
