# Bandit missing-data safety properties v1

The development test extra now installs Hypothesis. Generated OPE cases vary the
positive target probability assigned to an action whose behavior propensity is zero;
every case must return `NO_VALID_OPE` with no estimates. This checks the support rule
across a range of probability values rather than one fixed example.

Bandit portfolio candidates carry an explicit decision-time data coverage fraction.
If any risk/correlation input coverage is below 100%, the joint portfolio projection
fails closed to 100% CASH and assigns zero weight to every model. It does not
redistribute the missing arm's risk budget to other models. A generated property test
varies incomplete coverage to verify that invariant.

These tests protect the unit contracts; the session runner still needs to source
real coverage fractions and propagate missing-data states into these APIs.
