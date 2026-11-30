from copy import deepcopy

import pytest

from financial_brain.evidence.decision_manifest import (
    ManifestError,
    canonical_bytes,
    digest,
    feature_schema_digest,
)


H = "a" * 64


def _feature_evidence(source_id="kite-minute", source_sha=H):
    return [{
        "feature_id": "momentum_1d", "feature_version": "v1", "definition_sha256": H,
        "status": "AVAILABLE", "evaluated_at_utc": "2026-10-31T10:29:02Z",
        "observed_at_utc": "2026-10-31T10:29:00Z", "available_at_utc": "2026-10-31T10:29:01Z",
        "value_sha256": "b" * 64, "source_hashes": [{"source_id": source_id, "sha256": source_sha}],
        "missing_reason": None,
    }]


def sample():
    return {
        "schema": "fb.decision.v2", "day": "2026-10-31", "decision_id": "d-1",
        "author": "paper-research", "strategy_sha256": H, "model_sha256": H,
        "data_sha256": H, "universe_sha256": H, "picks_sha256": H,
        "calendar_sha256": H, "cost_model_sha256": H, "risk_limits_sha256": H,
        "decision_at_utc": "2026-10-31T10:30:00Z",
        "data_watermark_at_utc": "2026-10-31T10:29:01Z",
        "exchange_session_id": "NSE-CM-2026-10-31",
        "entry_earliest_at_utc": "2026-11-02T03:45:00Z",
        "exit_scheduled_at_utc": "2026-12-01T10:00:00Z",
        "holding_sessions": 20, "benchmark_id": "NIFTY500-TRI",
        "capital_inr": "100000",
        "predicted_return_fraction": "0.02", "predicted_cost_fraction": "0.002",
        "forecast": {"p10_fraction": "-0.05", "p50_fraction": "0.01",
                     "p90_fraction": "0.08", "probability_exceeds_cost": "0.55"},
        "no_trade_reasons": [],
        "selections": [
            {"lineage": "L2", "symbol": "B", "weight_fraction": "0.25", "quantity": 10},
            {"lineage": "L1", "symbol": "A", "weight_fraction": "0.25", "quantity": 10},
        ],
        "exclusions": [{"lineage": "L3", "reason": "stale quote"}],
        "sources": [{"source_id": "kite-minute", "sha256": H,
                     "published_at_utc": "2026-10-31T10:29:00Z",
                     "received_at_utc": "2026-10-31T10:29:01Z",
                     "available_at_utc": "2026-10-31T10:29:01Z"}],
        "feature_ids": ["momentum_1d"],
        "feature_schema_sha256": feature_schema_digest(_feature_evidence()),
        "feature_evidence": _feature_evidence(),
    }


def test_canonical_snapshot_is_stable_without_mutating_input():
    original = sample()
    before = deepcopy(original)
    encoded = canonical_bytes(original)
    assert original == before
    swapped = sample()
    swapped["selections"].reverse()
    assert canonical_bytes(swapped) == encoded
    assert digest(swapped) == digest(original)


def test_historical_v1_manifest_remains_readable_without_claiming_feature_proofs():
    historical = sample()
    historical["schema"] = "fb.decision.v1"
    for key in ("feature_ids", "feature_schema_sha256", "feature_evidence"):
        historical.pop(key)
    assert b'"schema":"fb.decision.v1"' in canonical_bytes(historical)


@pytest.mark.parametrize("change", [
    lambda x: x.update(predicted_cost_fraction="20"),
    lambda x: x.update(predicted_cost_fraction=float("nan")),
    lambda x: x.update(entry_earliest_at_utc="2026-10-31T10:00:00Z"),
    lambda x: x["sources"][0].update(received_at_utc="2026-10-31T10:31:00Z"),
    lambda x: x["sources"][0].update(received_at_utc="2026-10-31T10:28:00Z"),
    lambda x: x["sources"][0].update(available_at_utc="2026-10-31T10:29:00Z"),
    lambda x: x.update(data_watermark_at_utc="2026-10-31T10:31:00Z"),
    lambda x: x.update(data_watermark_at_utc="2026-10-31T10:29:00Z"),
    lambda x: x["selections"][1].update(lineage="L2"),
    lambda x: x["selections"][0].update(weight_fraction="0.9"),
    lambda x: x.update(schema="fb.decision.v3"),
    lambda x: x["forecast"].update(p10_fraction="0.1"),
    lambda x: x.update(capital_inr="-1"),
    lambda x: x.update(broker_order_id="not allowed"),
    lambda x: x.update(feature_ids=[]),
    lambda x: x["feature_evidence"].pop(),
    lambda x: x["feature_evidence"][0].update(available_at_utc="2026-10-31T10:31:00Z"),
    lambda x: x["feature_evidence"][0]["source_hashes"][0].update(sha256="c" * 64),
    lambda x: x.update(feature_schema_sha256="c" * 64),
])
def test_invalid_or_future_information_fails_closed(change):
    value = sample()
    change(value)
    with pytest.raises(ManifestError):
        canonical_bytes(value)


def test_revising_universe_or_picks_changes_digest():
    value = sample()
    revised = sample()
    revised["universe_sha256"] = "b" * 64
    assert digest(revised) != digest(value)
    revised = sample()
    revised["picks_sha256"] = "b" * 64
    assert digest(revised) != digest(value)


def test_v3_manifest_requires_and_binds_expected_tail_risk_and_uncertainty():
    value = sample()
    value.update({
        "schema": "fb.decision.v3",
        "expected_tail_loss_fraction": "0.04",
        "tail_loss_uncertainty_fraction": "0.01",
        "risk_budget_fraction": "0.08",
        "tail_risk_evidence_sha256": "c" * 64,
    })
    encoded = canonical_bytes(value)
    for field in ("expected_tail_loss_fraction", "tail_loss_uncertainty_fraction",
                  "risk_budget_fraction", "tail_risk_evidence_sha256"):
        changed = deepcopy(value)
        changed[field] = "0.02" if field != "tail_risk_evidence_sha256" else "d" * 64
        assert canonical_bytes(changed) != encoded


@pytest.mark.parametrize("change", [
    lambda x: x.pop("expected_tail_loss_fraction"),
    lambda x: x.update(tail_loss_uncertainty_fraction="NaN"),
    lambda x: x.update(risk_budget_fraction="0"),
    lambda x: x.update(tail_risk_evidence_sha256="bad"),
])
def test_v3_manifest_rejects_missing_or_invalid_tail_risk_fields(change):
    value = sample()
    value.update({
        "schema": "fb.decision.v3",
        "expected_tail_loss_fraction": "0.04",
        "tail_loss_uncertainty_fraction": "0.01",
        "risk_budget_fraction": "0.08",
        "tail_risk_evidence_sha256": "c" * 64,
    })
    change(value)
    with pytest.raises(ManifestError):
        canonical_bytes(value)


def test_missing_feature_requires_explicit_availability_record():
    value = sample()
    feature = value["feature_evidence"][0]
    feature.update({"status": "MISSING", "evaluated_at_utc": "2026-10-31T10:29:02Z",
                    "observed_at_utc": None, "available_at_utc": None, "value_sha256": None,
                    "source_hashes": [], "missing_reason": "SOURCE_NOT_PUBLISHED"})
    value["feature_schema_sha256"] = feature_schema_digest(value["feature_evidence"])
    assert b'"status":"MISSING"' in canonical_bytes(value)
    feature["missing_reason"] = " "
    with pytest.raises(ManifestError, match="missing feature reason"):
        canonical_bytes(value)
