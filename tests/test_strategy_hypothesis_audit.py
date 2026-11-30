from dataclasses import replace
from datetime import date

import pytest

from financial_brain.research.strategy_hypothesis_audit import (
    HypothesisAuditError,
    HypothesisTestabilitySpec,
    MarketDataAssetEvidence,
    NaturalExperimentEvidence,
    RequiredMarketData,
    TestabilityReason as AuditReason,
    TestabilityStatus as AuditStatus,
    audit_hypothesis_testability,
)
from test_strategy_grammar import _grammar


START = date(2020, 1, 1)
END = date(2024, 12, 31)


def _requirement():
    return RequiredMarketData("eod-prices", "NSE", "cash-equity-eod",
                              ("open", "high", "low", "close", "volume"),
                              "1d", START, END, 0.95)


def _asset(**changes):
    values = {
        "asset_id": "nse-eod", "market": "NSE", "source_family": "cash-equity-eod",
        "fields": ("open", "high", "low", "close", "volume"), "frequency": "1d",
        "period_start": START, "period_end": END, "coverage": 0.99,
        "source_manifest_sha256": "a" * 64, "point_in_time_verified": True,
    }
    values.update(changes)
    return MarketDataAssetEvidence(**values)


def _experiment(**changes):
    values = {
        "experiment_id": "nse-auction-rule-change", "family": "staggered-policy-rollout",
        "market": "NSE", "period_start": START, "period_end": END, "event_count": 24,
        "source_manifest_sha256": "b" * 64, "assignment_mechanism_documented": True,
        "balance_test_passed": True, "exclusion_restriction_justified": True,
    }
    values.update(changes)
    return NaturalExperimentEvidence(**values)


def _spec(*, natural=False):
    return HypothesisTestabilitySpec(
        _grammar().candidate_hypothesis_id, "NSE", (_requirement(),), natural,
        "staggered-policy-rollout" if natural else None,
        START if natural else None, END if natural else None, 20 if natural else 0,
    )


def _audit(spec, data_assets, experiments=()):
    return audit_hypothesis_testability(
        _grammar(), spec, dataset_manifest_sha256="c" * 64,
        data_assets=tuple(data_assets), natural_experiments=tuple(experiments),
    )


def test_missing_required_market_data_returns_not_testable_with_reason_and_hash():
    report = _audit(_spec(), ())
    assert report.status is AuditStatus.NOT_TESTABLE
    assert report.findings[0].reason is AuditReason.MISSING_MARKET_DATA
    assert report.verify_hash()


@pytest.mark.parametrize(("asset", "reason"), [
    (_asset(fields=("close",)), AuditReason.MISSING_REQUIRED_FIELDS),
    (_asset(frequency="1m"), AuditReason.REQUIRED_FREQUENCY_UNAVAILABLE),
    (_asset(period_start=date(2020, 1, 2)), AuditReason.REQUIRED_PERIOD_UNAVAILABLE),
    (_asset(coverage=0.7), AuditReason.DATA_COVERAGE_BELOW_MINIMUM),
    (_asset(point_in_time_verified=False), AuditReason.POINT_IN_TIME_UNVERIFIED),
])
def test_inadequate_data_coverage_returns_not_testable(asset, reason):
    report = _audit(_spec(), (asset,))
    assert report.status is AuditStatus.NOT_TESTABLE
    assert reason in {row.reason for row in report.findings}


def test_missing_required_natural_experiment_returns_not_testable():
    report = _audit(_spec(natural=True), (_asset(),))
    assert report.status is AuditStatus.NOT_TESTABLE
    assert AuditReason.NATURAL_EXPERIMENT_NOT_FOUND in {row.reason for row in report.findings}


def test_weak_natural_experiment_design_is_not_testable_but_complete_design_is():
    incomplete = _audit(_spec(natural=True), (_asset(),),
                        (_experiment(balance_test_passed=False),))
    assert incomplete.status is AuditStatus.NOT_TESTABLE
    assert incomplete.findings[0].reason is AuditReason.NATURAL_EXPERIMENT_IDENTIFICATION_INCOMPLETE

    complete = _audit(_spec(natural=True), (_asset(),), (_experiment(),))
    assert complete.status is AuditStatus.TESTABLE
    assert complete.findings == ()
    assert complete.matched_data_asset_ids == ("nse-eod",)
    assert complete.matched_experiment_ids == ("nse-auction-rule-change",)
    assert complete.verify_hash()
    assert not replace(complete, status=AuditStatus.NOT_TESTABLE).verify_hash()


def test_audit_spec_requires_a_declared_data_or_natural_experiment_requirement():
    with pytest.raises(HypothesisAuditError, match="requires data or a natural-experiment"):
        HypothesisTestabilitySpec("idea", "NSE", (), False)
