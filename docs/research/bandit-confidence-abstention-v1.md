# Bandit confidence abstention v1

`select_with_confidence_abstention()` builds arm intervals from each linear
selector's posterior mean and configured confidence-scaled standard error. It first
compares the highest-mean arm's lower bound with CASH's zero-return upper bound; if
they overlap, it records `TOP_ARM_OVERLAPS_CASH_CONFIDENCE` and emits a CASH-only
distribution. If the best arm clears CASH but overlaps another arm's upper bound,
it records `TOP_ARM_CONFIDENCE_INTERVALS_OVERLAP` and also abstains to CASH.

When the top arm is separated, the frozen UCB or Thompson decision and its logged
behavior probabilities are retained. The receipt includes intervals, the underlying
model hash, and the abstention result. The output cannot authorize physical execution.

The function is not yet connected to production decisions or durable decision
receipts. Interval calibration and prospective coverage also remain to be established;
this is a conservative policy rule, not evidence that the intervals are calibrated.
