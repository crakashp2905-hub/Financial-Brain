from __future__ import annotations

from dataclasses import replace

import pytest

from financial_brain.forward_edge.alpha_liquidity import (
    AlphaLiquidityError,
    ContractAlphaAttribution,
    ContractLiquidityEvidence,
    build_alpha_liquidity_concentration_report,
)


def _alpha() -> tuple[ContractAlphaAttribution, ...]:
    return (ContractAlphaAttribution("NSE:OPT-A", 60_000.0, "a" * 64),
            ContractAlphaAttribution("NSE:OPT-B", 40_000.0, "b" * 64))


def _liquidity(instrument: str = "NSE:OPT-A", **changes) -> ContractLiquidityEvidence:
    row = ContractLiquidityEvidence(instrument, 20, 20, 20, 40, 40,
                                    "LIVE_OBSERVED", "c" * 64)
    return replace(row, **changes)


def test_missing_depth_mapping_flags_positive_alpha_concentration_as_unknown() -> None:
    report = build_alpha_liquidity_concentration_report(
        alpha=_alpha(), liquidity=(_liquidity("NSE:OPT-B"),))
    contracts = {row["instrument_id"]: row for row in report["contracts"]}

    assert contracts["NSE:OPT-A"]["liquidity_evidence_status"] == "UNKNOWN_DEPTH_EVIDENCE_MISSING"
    assert contracts["NSE:OPT-A"]["positive_alpha_contribution_share"] == pytest.approx(0.6)
    assert contracts["NSE:OPT-A"]["alpha_concentrated_in_weak_liquidity_evidence"] is True
    assert contracts["NSE:OPT-B"]["liquidity_evidence_status"] == "SUFFICIENT_OBSERVED_COVERAGE"
    assert report["summary"]["assessment"] == "FLAG_ALPHA_CONCENTRATED_IN_UNKNOWN_OR_LIMITED_LIQUIDITY_EVIDENCE"
    assert report["promotion_inference_allowed"] is False


def test_sample_limited_depth_and_trade_observations_remain_separately_visible() -> None:
    evidence = _liquidity(depth_observation_count=10, trade_observation_count=12)
    report = build_alpha_liquidity_concentration_report(alpha=_alpha(), liquidity=(evidence,))
    row = next(item for item in report["contracts"] if item["instrument_id"] == "NSE:OPT-A")

    assert row["liquidity_evidence_status"] == "SAMPLE_SIZE_OR_COVERAGE_LIMITED"
    assert row["depth_observation_count"] == 10
    assert row["trade_observation_count"] == 12
    assert report["summary"]["alpha_share_with_unknown_or_limited_liquidity_evidence"] == pytest.approx(1.0)


def test_fixture_evidence_does_not_become_observed_coverage() -> None:
    evidence = _liquidity(evidence_class="FIXTURE")
    report = build_alpha_liquidity_concentration_report(alpha=_alpha(), liquidity=(evidence,))
    row = next(item for item in report["contracts"] if item["instrument_id"] == "NSE:OPT-A")
    assert row["liquidity_evidence_status"] == "UNVERIFIED_DEPTH_SOURCE"


def test_coverage_shortfall_is_labeled_without_imputing_missing_depth() -> None:
    evidence = _liquidity(quote_covered_sessions=18, depth_covered_sessions=18)
    report = build_alpha_liquidity_concentration_report(alpha=_alpha(), liquidity=(evidence,))
    row = next(item for item in report["contracts"] if item["instrument_id"] == "NSE:OPT-A")
    assert row["liquidity_evidence_status"] == "SAMPLE_SIZE_OR_COVERAGE_LIMITED"
    assert row["depth_coverage_fraction"] == pytest.approx(0.9)


def test_no_positive_alpha_and_sufficient_evidence_dont_raise_concentration_flag() -> None:
    alpha = (ContractAlphaAttribution("NSE:OPT-A", -1_000.0, "a" * 64),)
    report = build_alpha_liquidity_concentration_report(alpha=alpha, liquidity=(_liquidity(),))
    assert report["summary"]["assessment"] == "NO_POSITIVE_ALPHA_TO_ASSESS"
    assert report["summary"]["positive_alpha_total_inr"] == 0


@pytest.mark.parametrize("evidence", [
    _liquidity(depth_covered_sessions=21),
    _liquidity(depth_observation_count=-1),
    _liquidity(source_sha256="z" * 64),
    _liquidity(scheduled_sessions=0),
])
def test_invalid_coverage_evidence_fails_closed(evidence) -> None:
    with pytest.raises(AlphaLiquidityError):
        build_alpha_liquidity_concentration_report(alpha=_alpha(), liquidity=(evidence,))


def test_duplicate_alpha_ids_and_unattributed_liquidity_fail_closed() -> None:
    row = _alpha()[0]
    with pytest.raises(AlphaLiquidityError):
        build_alpha_liquidity_concentration_report(alpha=(row, row), liquidity=())
    with pytest.raises(AlphaLiquidityError, match="unattributed"):
        build_alpha_liquidity_concentration_report(alpha=_alpha(), liquidity=(_liquidity("NSE:UNKNOWN"),))
