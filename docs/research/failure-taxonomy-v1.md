# Research failure taxonomy v1

The versioned taxonomy classifies leakage, impossible fills, fees, missing rights, invalid nulls, overfit, low power, and regime shift. Each finding binds an exact behavior-defining variant, result and source hashes, detection method, explanation, prevention action, evidence quality, and timestamp. Summaries report category/family counts and explicitly avoid causal or universal family-rejection claims.

Findings convert into the existing append-only `FailureMemory`. Only direct, exact-variant evidence may reduce repeat priority; summary-only or incomplete imports cannot penalize a variant. New variants are unaffected. The taxonomy does not automatically diagnose failures from raw trades, and the current imported failure corpus does not cover every category. Coverage and production learning remain incomplete.
