# Predeclared Evidence Decay Calibration v1

This module provides a fail-closed research method for deciding whether an arm's
historical prospective outcomes should receive exponentially decaying evidence
weights. It does not claim that recency weighting improves trading returns.

## Frozen design

`EvidenceDecayPlan` freezes the arm and base policy identities, preregistration
hash and timestamp, candidate half-life grid, warmup, selection and validation
window lengths, session-block length, bootstrap replicate count, and trial
number/budget. Calibration observations must be quote-backed prospective
outcomes with after-cost return labels and immutable source-event hashes. The
first eligible observation must occur after preregistration.

Candidate half-lives are compared with equal weighting by expanding-window
forecast mean squared error on the selection window. The selected candidate is
then evaluated only on a later untouched validation window. A deterministic
circular session-block bootstrap produces a trial-budget-adjusted interval for
the paired MSE difference (decay minus equal weighting). Decay is enabled only
when the complete adjusted interval is below zero. Otherwise the result is
disabled; a selection-window failure does not inspect the holdout.

## As-of use

Applying a calibration recomputes its frozen-window receipt, checks the plan and
evidence hashes, requires a later as-of session, and includes only outcomes that
had matured by that session's decision timestamp. Missing sequences, forged
receipts, changed candidate grids, immature outcomes, or applications inside
the calibration window are rejected. Disabled calibrations produce unit weights.

## Scope and limitations

This is a reusable research component with synthetic contract tests. It is not
yet wired to the production learning/session runner, protected preregistration
registry, durable calibration store, or actual forward evidence. Its block
bootstrap interval is a conservative engineering gate, not proof of a
universally calibrated confidence interval. Therefore checklist item SL-11-17
remains PARTIAL until production wiring and prospective evidence are recorded.
