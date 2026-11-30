from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.index_portfolio_guard import (
    IndexPortfolioRiskError,
    evaluate_index_portfolio_risk,
    seal_index_portfolio_risk_evidence,
)

NOW = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
KEYS = ["BETA:NIFTY", "INDEX:NIFTY_50", "SECTOR:FINANCIALS"]


def policy():
    return {
        "schema": "fb.index-cross-asset-risk-policy.v1", "policy_id": "portfolio-risk-v1",
        "max_age_ms": 5000, "max_total_gross_inr": "1000000",
        "max_unresolved_gross_inr": "1000", "required_keys": KEYS,
        "limits_inr": {key: {"max_abs_net_inr": "50000", "max_gross_inr": "75000"}
                        for key in KEYS},
    }


def evidence(**changes):
    values = {
        "schema": "fb.index-cross-asset-risk-evidence.v1",
        "as_of_utc": (NOW - timedelta(milliseconds=1000)).isoformat(),
        "observed_at_utc": (NOW - timedelta(milliseconds=900)).isoformat(),
        "received_at_utc": (NOW - timedelta(milliseconds=800)).isoformat(),
        "available_at_utc": (NOW - timedelta(milliseconds=700)).isoformat(),
        "current_net_exposures_inr": {key: "10000" for key in KEYS},
        "current_gross_exposures_inr": {key: "10000" for key in KEYS},
        "candidate_net_exposures_inr": {key: "5000" for key in KEYS},
        "candidate_gross_exposures_inr": {key: "5000" for key in KEYS},
        "current_total_gross_inr": "30000", "candidate_total_gross_inr": "15000",
        "unresolved_gross_inr": "0", "portfolio_snapshot_sha256": "a" * 64,
        "candidate_risk_source_sha256": "b" * 64,
        "source_refs": ["portfolio-ledger:sha256:a", "option-greeks:sha256:b"],
    }
    return seal_index_portfolio_risk_evidence(values | changes)


def test_permitted_cross_asset_exposure_is_hash_bound_and_reports_aggregates():
    verdict = evaluate_index_portfolio_risk(policy=policy(), evidence=evidence(), decision_at=NOW)
    assert verdict.allowed
    assert verdict.reason_codes == ()
    assert verdict.exposures_after_inr["INDEX:NIFTY_50"] == {"net": "15000", "gross": "15000"}
    assert verdict.total_gross_inr == "45000"
    assert len(verdict.policy_sha256) == len(verdict.evidence_sha256) == 64


@pytest.mark.parametrize(("changes", "reason"), [
    ({"candidate_net_exposures_inr": {key: "50000" for key in KEYS},
      "candidate_gross_exposures_inr": {key: "50000" for key in KEYS}}, "NET_CAP"),
    ({"candidate_gross_exposures_inr": {key: "80000" for key in KEYS}}, "GROSS_CAP"),
    ({"candidate_total_gross_inr": "1000000"}, "TOTAL_GROSS_CAP"),
    ({"unresolved_gross_inr": "1001"}, "UNRESOLVED_EXPOSURE_CAP"),
])
def test_each_aggregate_policy_limit_denies_new_risk(changes, reason):
    verdict = evaluate_index_portfolio_risk(policy=policy(), evidence=evidence(**changes), decision_at=NOW)
    assert not verdict.allowed
    assert any(code.startswith(reason) for code in verdict.reason_codes)


def test_missing_source_coverage_staleness_hash_tampering_and_gross_understatement_fail_closed():
    missing = evidence(candidate_net_exposures_inr={key: "5000" for key in KEYS[:-1]},
                       candidate_gross_exposures_inr={key: "5000" for key in KEYS[:-1]})
    with pytest.raises(IndexPortfolioRiskError, match="required key"):
        evaluate_index_portfolio_risk(policy=policy(), evidence=missing, decision_at=NOW)

    stale = evidence(available_at_utc=(NOW - timedelta(seconds=6)).isoformat())
    with pytest.raises(IndexPortfolioRiskError, match="future-dated or stale"):
        evaluate_index_portfolio_risk(policy=policy(), evidence=stale, decision_at=NOW)

    stale_snapshot = evidence(as_of_utc=(NOW - timedelta(seconds=6)).isoformat())
    with pytest.raises(IndexPortfolioRiskError, match="snapshot is stale"):
        evaluate_index_portfolio_risk(policy=policy(), evidence=stale_snapshot, decision_at=NOW)

    tampered = evidence()
    tampered["candidate_total_gross_inr"] = "1"
    with pytest.raises(IndexPortfolioRiskError, match="hash does not verify"):
        evaluate_index_portfolio_risk(policy=policy(), evidence=tampered, decision_at=NOW)

    understated = evidence(candidate_net_exposures_inr={key: "50000" for key in KEYS},
                           candidate_gross_exposures_inr={key: "1" for key in KEYS})
    with pytest.raises(IndexPortfolioRiskError, match="understates"):
        evaluate_index_portfolio_risk(policy=policy(), evidence=understated, decision_at=NOW)
