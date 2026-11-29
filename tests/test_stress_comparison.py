import pytest

from financial_brain.learning.stress_comparison import (
    FrozenStressMatrix,
    PolicyExposure,
    PolicyFamily,
    StressCase,
    StressComparisonError,
    compare_policies_on_stress_matrix,
)

_HASH = "a" * 64


def _matrix():
    return FrozenStressMatrix(
        "synthetic-v1", "hand-authored unit-test stress cases", _HASH,
        (StressCase("gap", {"A": -0.2, "B": 0.05}, 80, 0.5),
         StressCase("rally", {"A": 0.1, "B": 0.02}, 10, 1.0)),
    )


def _decisions(matrix=None):
    matrix = matrix or _matrix()
    rows = []
    for policy in PolicyFamily:
        version = (hex(ord(policy.value[0]))[2:] * 64)[:64]
        for case in matrix.cases:
            weights = {"A": 0.5} if policy is not PolicyFamily.FIXED_CHAMPION else {"B": 0.5}
            rows.append(PolicyExposure(policy, case.case_id, version, weights))
    return tuple(rows)


def test_all_policy_families_use_same_frozen_matrix_and_report_net_costs():
    matrix = _matrix()
    report = compare_policies_on_stress_matrix(
        matrix=matrix, decisions=_decisions(matrix), starting_equity=100_000)

    assert report.synthetic is True
    assert report.matrix_sha256 == matrix.matrix_sha256
    assert set(report.results) == set(PolicyFamily)
    assert all(result.matrix_sha256 == matrix.matrix_sha256
               for result in report.results.values())
    assert report.results[PolicyFamily.ONLINE_BANDIT].cases[0].execution_cost == 800
    assert report.results[PolicyFamily.ONLINE_BANDIT].worst_case_id == "gap"
    assert len(report.report_sha256) == 64


def test_report_is_deterministic_and_case_order_independent():
    matrix = _matrix()
    first = compare_policies_on_stress_matrix(
        matrix=matrix, decisions=_decisions(matrix), starting_equity=100_000)
    second = compare_policies_on_stress_matrix(
        matrix=matrix, decisions=tuple(reversed(_decisions(matrix))), starting_equity=100_000)
    assert first.report_sha256 == second.report_sha256


def test_missing_policy_case_is_not_silently_dropped():
    rows = _decisions()
    with pytest.raises(StressComparisonError, match="every policy/case pair"):
        compare_policies_on_stress_matrix(
            matrix=_matrix(), decisions=rows[:-1], starting_equity=100_000)


def test_duplicate_policy_case_is_rejected():
    rows = _decisions()
    with pytest.raises(StressComparisonError, match="every policy/case pair"):
        compare_policies_on_stress_matrix(
            matrix=_matrix(), decisions=(*rows, rows[0]), starting_equity=100_000)


def test_policy_version_cannot_change_within_the_frozen_matrix():
    rows = list(_decisions())
    changed = rows[1]
    rows[1] = PolicyExposure(changed.policy, changed.case_id, "b" * 64, changed.weights)
    with pytest.raises(StressComparisonError, match="one frozen version"):
        compare_policies_on_stress_matrix(
            matrix=_matrix(), decisions=tuple(rows), starting_equity=100_000)


def test_gross_exposure_cap_and_instrument_scope_are_enforced():
    matrix = _matrix()
    rows = list(_decisions(matrix))
    rows[0] = PolicyExposure(rows[0].policy, rows[0].case_id,
                             rows[0].policy_version_sha256, {"A": 1.0, "B": 0.1})
    with pytest.raises(StressComparisonError, match="gross-exposure cap"):
        compare_policies_on_stress_matrix(
            matrix=matrix, decisions=tuple(rows), starting_equity=100_000)

    rows = list(_decisions(matrix))
    rows[0] = PolicyExposure(rows[0].policy, rows[0].case_id,
                             rows[0].policy_version_sha256, {"OTHER": 0.1})
    with pytest.raises(StressComparisonError, match="outside the matrix"):
        compare_policies_on_stress_matrix(
            matrix=matrix, decisions=tuple(rows), starting_equity=100_000)


def test_matrix_must_be_explicitly_synthetic_and_cover_identical_universe():
    with pytest.raises(StressComparisonError, match="synthetic stress matrices only"):
        FrozenStressMatrix("real", "unreviewed market data", _HASH,
                           (StressCase("a", {"A": 0.0}, 0),
                            StressCase("b", {"A": 0.0}, 0)), synthetic=False)
    with pytest.raises(StressComparisonError, match="same frozen instrument universe"):
        FrozenStressMatrix("bad", "test", _HASH,
                           (StressCase("a", {"A": 0.0}, 0),
                            StressCase("b", {"B": 0.0}, 0)))
