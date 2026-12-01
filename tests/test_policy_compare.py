import hashlib
import json
from datetime import datetime, timezone

import pytest

from financial_brain.cli import main
from financial_brain.learning.policy_compare import (
    PolicyComparisonError,
    compare_registered_policies,
)
from financial_brain.learning.policy_registry import PolicyArtifact, PolicyRegistry


def _sha(value: int) -> str:
    return f"{value:064x}"


def _comparison_payload():
    protocol = {
        "expected_sessions": [f"2026-01-{day:02d}" for day in range(1, 9)],
        "cost_schedule_sha256": _sha(70),
        "refusal_rules_sha256": _sha(71),
        "expected_block_length": 2.0,
        "resamples": 500,
        "seed": 13,
        "minimum_sessions": 6,
        "confidence_level": 0.95,
    }
    protocol_hash = hashlib.sha256(json.dumps(
        protocol, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    rows = []
    for index, session in enumerate(protocol["expected_sessions"]):
        champion_return = 0.0 if index == 0 else 0.001 * index
        challenger_return = 0.0 if index == 0 else champion_return + 0.0005
        rows.append({
            "session": session,
            "market_snapshot_sha256": _sha(100 + index),
            "champion": {"outcome": "CASH" if index == 0 else "CLOSED",
                         "net_return": champion_return, "source_sha256": _sha(200 + index)},
            "challenger": {"outcome": "CASH" if index == 0 else "CLOSED",
                           "net_return": challenger_return, "source_sha256": _sha(300 + index)},
        })
    return {"schema": "fb.policy-comparison-input.v1", "champion_id": "champion-v1",
            "challenger_id": "challenger-v2", "protocol": protocol, "sessions": rows}, protocol_hash


def _registry(path, protocol_hash):
    registry = PolicyRegistry(path)
    for index, policy_id in enumerate(("champion-v1", "challenger-v2"), start=1):
        artifact = PolicyArtifact(
            policy_id, _sha(index), _sha(index + 10), _sha(30), _sha(31),
            {"close": "v1"}, _sha(32), _sha(33), protocol_hash)
        registry.register(artifact, event_id=f"candidate-{index}", actor_id="research",
                          reason="register frozen policy artifact", actor_type="RESEARCHER",
                          evidence_sha256=_sha(40 + index),
                          occurred_at=datetime(2025, 12, 1, tzinfo=timezone.utc))
    return registry


def test_registry_compare_returns_paired_delta_confidence_and_verifiable_provenance(tmp_path):
    payload, protocol_hash = _comparison_payload()
    comparison_path = tmp_path / "comparison.json"
    comparison_path.write_text(json.dumps(payload), encoding="utf-8")
    registry_path = tmp_path / "policies.sqlite"
    registry = _registry(registry_path, protocol_hash)
    assert registry.verify()
    before_events = registry.events()
    registry.close()

    report = compare_registered_policies(registry_path, comparison_path)
    assert report["registry_verified"]
    assert report["paired_sessions"] == report["expected_sessions"] == 8
    assert report["minimum_sessions_met"]
    assert report["mean_paired_net_return_delta"] == pytest.approx(0.0004375)
    assert report["paired_delta_confidence_interval"][0] <= report["mean_paired_net_return_delta"]
    assert report["paired_delta_confidence_interval"][1] >= report["mean_paired_net_return_delta"]
    assert report["report_sha256"]
    assert report["policy_status"] == {"champion-v1": "CANDIDATE", "challenger-v2": "CANDIDATE"}
    assert report["session_provenance"][0]["champion_source_sha256"] == _sha(200)
    assert report["session_provenance"][0]["champion_outcome"] == "CASH"
    assert report["session_provenance"][0]["challenger_net_return"] == 0.0
    assert "no multiplicity correction" in report["interpretation"]
    assert not report["promotion_allowed"]
    report_body = dict(report)
    report_sha256 = report_body.pop("report_sha256")
    assert report_sha256 == hashlib.sha256(json.dumps(
        report_body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    assert compare_registered_policies(registry_path, comparison_path) == report

    registry = PolicyRegistry(registry_path)
    assert registry.events() == before_events
    registry.close()


def test_registry_compare_cli_writes_report_without_overwriting_inputs(tmp_path, capsys):
    payload, protocol_hash = _comparison_payload()
    comparison_path = tmp_path / "comparison.json"
    comparison_path.write_text(json.dumps(payload), encoding="utf-8")
    registry_path = tmp_path / "policies.sqlite"
    _registry(registry_path, protocol_hash).close()
    output = tmp_path / "report.json"

    assert main(["registry", "compare", "--registry", str(registry_path),
                 "--comparison", str(comparison_path), "--output", str(output)]) == 0
    assert capsys.readouterr().out == ""
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "fb.policy-comparison-report.v1"
    assert report["report_sha256"]

    assert main(["registry", "compare", "--registry", str(registry_path),
                 "--comparison", str(comparison_path), "--output", str(comparison_path)]) == 2


def test_registry_compare_rejects_missing_paired_data_protocol_mismatch_and_fake_cash(tmp_path):
    payload, protocol_hash = _comparison_payload()
    comparison_path = tmp_path / "comparison.json"
    registry_path = tmp_path / "policies.sqlite"
    _registry(registry_path, protocol_hash).close()

    payload["sessions"] = payload["sessions"][:-1]
    comparison_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PolicyComparisonError, match="every frozen session"):
        compare_registered_policies(registry_path, comparison_path)

    payload, _ = _comparison_payload()
    payload["sessions"][0]["champion"]["net_return"] = 0.1
    comparison_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PolicyComparisonError, match="cash-day return"):
        compare_registered_policies(registry_path, comparison_path)

    payload, _ = _comparison_payload()
    payload["protocol"]["confidence_level"] = 0.90
    comparison_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PolicyComparisonError, match="protocol digest differs"):
        compare_registered_policies(registry_path, comparison_path)


def test_registry_compare_keeps_unresolved_sessions_visible_but_out_of_inference(tmp_path):
    payload, protocol_hash = _comparison_payload()
    payload["sessions"][1]["challenger"] = {
        "outcome": "UNRESOLVED", "net_return": None, "source_sha256": _sha(401)}
    comparison_path = tmp_path / "comparison.json"
    comparison_path.write_text(json.dumps(payload), encoding="utf-8")
    registry_path = tmp_path / "policies.sqlite"
    _registry(registry_path, protocol_hash).close()

    report = compare_registered_policies(registry_path, comparison_path)
    assert report["expected_sessions"] == 8
    assert report["paired_sessions"] == 7
    assert report["unresolved_sessions"] == ["2026-01-02"]
    assert report["minimum_sessions_met"]  # Seven resolved sessions meet the frozen six-session minimum.
    assert report["session_provenance"][1]["challenger_net_return"] is None


def test_registry_compare_withholds_block_interval_when_pair_count_is_too_short(tmp_path):
    payload, protocol_hash = _comparison_payload()
    for row in payload["sessions"][1:]:
        row["challenger"] = {"outcome": "UNRESOLVED", "net_return": None,
                             "source_sha256": _sha(500 + int(row["session"][-2:]))}
    comparison_path = tmp_path / "comparison.json"
    comparison_path.write_text(json.dumps(payload), encoding="utf-8")
    registry_path = tmp_path / "policies.sqlite"
    _registry(registry_path, protocol_hash).close()

    report = compare_registered_policies(registry_path, comparison_path)
    assert report["paired_sessions"] == 1
    assert report["paired_delta_confidence_interval"] is None
    assert report["confidence_interval_status"] == "INSUFFICIENT_PAIRED_SESSIONS_FOR_BLOCK_BOOTSTRAP"
