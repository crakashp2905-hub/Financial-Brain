from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from financial_brain.agents.research_campaign import Campaign, Candidate, seal_contract
from financial_brain.agents.research_outcome_archive import ArchiveConflict, ResearchOutcomeArchive

GATE = {
    "effective_sample_size": 80, "minimum_sample_size": 30, "leakage_detected": False,
    "data_fresh": True, "rights_allowed": True, "expected_gross_edge_bps": 20,
    "expected_cost_bps": 5, "action_safe": True, "evidence_sha256": "a" * 64,
}
OUTCOME_EVIDENCE = {
    "evidence_id": "archive-fixture-evidence",
    "sha256": "a" * 64,
    "available_at_utc": "2026-11-30T09:00:00Z",
    "source_id": "fixture-catalog-v1",
}


def result(outcome: str = "NO_EDGE_FOUND", gate: dict | None = None) -> dict:
    candidate = Candidate(
        hypothesis_id="child-1", parent_hypothesis_id="parent-1", family_id="family-1",
        title="negative fixture finding", proposal="sealed fixture proposal",
        data_availability="point-in-time fixture", mechanism="fixed mechanism",
        distinction_from_failures="different from baseline",
        evaluation_contract={"dataset": "fixture-v1", "costs": "costs-v1"},
    )
    campaign = Campaign()
    value = campaign.rehearse(candidate, {
        "contract_sha256": seal_contract(candidate.evaluation_contract),
        "metrics": {"net_return": -0.01}, "outcome": outcome,
        "research_gate": gate or GATE,
        "outcome_evidence": OUTCOME_EVIDENCE,
        "evaluated_at_utc": "2026-11-30T10:00:00Z",
    })
    value["trace_sha256"] = campaign.events[-1]["sha256"]
    return value


def test_negative_outcome_archive_is_durable_idempotent_and_hash_chained(tmp_path) -> None:
    path = tmp_path / "archive.sqlite"
    archive = ResearchOutcomeArchive(path)
    first = archive.archive(result(), hashlib.sha256(b"fixture").hexdigest())
    repeated = archive.archive(result(), hashlib.sha256(b"fixture").hexdigest())

    assert first["created"] is True
    assert repeated["created"] is False
    assert first["record_sha256"] == repeated["record_sha256"]
    reopened = ResearchOutcomeArchive(path)
    assert reopened.verify()
    assert len(reopened.records()) == 1
    assert reopened.records()[0]["outcome"] == "NO_EDGE_FOUND"
    assert reopened.records()[0]["research_gate_eligible"] is True
    assert reopened.records()[0]["rejection_codes"] == []
    assert reopened.records()[0]["research_outcome"]["status"] == "NO_EDGE"
    assert reopened.records()[0]["research_outcome"]["evidence_tier"] == "FIXTURE"
    assert reopened.records()[0]["research_outcome"]["promotion_authority"] is False


def test_rejected_outcome_is_archived_but_review_request_is_not(tmp_path) -> None:
    archive = ResearchOutcomeArchive(tmp_path / "archive.sqlite")
    archive.archive(result("REJECTED"), hashlib.sha256(b"fixture").hexdigest())
    with pytest.raises(ValueError, match="only NO_EDGE_FOUND and REJECTED"):
        archive.archive(result("REVIEW_REQUESTED"), hashlib.sha256(b"fixture").hexdigest())


def test_archive_preserves_reason_codes_for_gate_rejected_candidate(tmp_path) -> None:
    rejected_gate = GATE | {
        "effective_sample_size": 2,
        "leakage_detected": True,
        "data_fresh": False,
        "rights_allowed": None,
        "expected_gross_edge_bps": 2,
        "expected_cost_bps": 5,
        "action_safe": False,
    }
    archive = ResearchOutcomeArchive(tmp_path / "archive.sqlite")
    stored = archive.archive(result("NO_EDGE_FOUND", rejected_gate), hashlib.sha256(b"fixture").hexdigest())

    assert stored["outcome"] == "REJECTED"
    assert stored["research_gate_eligible"] is False
    assert stored["rejection_codes"] == [
        "INSUFFICIENT_SAMPLE", "LEAKAGE_DETECTED", "STALE_DATA", "MISSING_RIGHTS",
        "EXCESSIVE_COST", "UNSAFE_ACTION",
    ]
    assert archive.verify()


def test_conflicting_result_for_hypothesis_is_not_overwritten(tmp_path) -> None:
    archive = ResearchOutcomeArchive(tmp_path / "archive.sqlite")
    fixture_hash = hashlib.sha256(b"fixture").hexdigest()
    archive.archive(result(), fixture_hash)
    changed = result()
    changed["metrics"] = {"net_return": 0.50}
    with pytest.raises(ArchiveConflict, match="different immutable"):
        archive.archive(changed, fixture_hash)
    assert archive.verify()
    assert archive.records()[0]["metrics"] == {"net_return": -0.01}


def test_archive_database_rejects_update_and_delete(tmp_path) -> None:
    path = tmp_path / "archive.sqlite"
    archive = ResearchOutcomeArchive(path)
    archive.archive(result(), hashlib.sha256(b"fixture").hexdigest())
    con = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("UPDATE research_outcome_archive SET record_json='{}'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM research_outcome_archive")
    con.close()


def test_archive_verifier_detects_record_tampering(tmp_path) -> None:
    path = tmp_path / "archive.sqlite"
    archive = ResearchOutcomeArchive(path)
    archive.archive(result(), hashlib.sha256(b"fixture").hexdigest())
    con = sqlite3.connect(path)
    con.execute("DROP TRIGGER research_outcome_archive_no_update")
    con.execute("UPDATE research_outcome_archive SET record_json='{}'")
    con.commit()
    con.close()
    assert not archive.verify()


@pytest.mark.parametrize("legacy_version", ["v1", "v2", "v3"])
def test_archive_verifier_keeps_legacy_records_readable(tmp_path, legacy_version: str) -> None:
    path = tmp_path / f"legacy-{legacy_version}-archive.sqlite"
    archive = ResearchOutcomeArchive(path)
    created = archive.archive(result(), hashlib.sha256(b"fixture").hexdigest())
    con = sqlite3.connect(path)
    con.execute("DROP TRIGGER research_outcome_archive_no_update")
    row = con.execute("SELECT content_sha256, record_sha256, record_json FROM research_outcome_archive").fetchone()
    record = json.loads(row[2])
    record["schema"] = f"fb.research-outcome-archive.{legacy_version}"
    if legacy_version == "v1":
        record.pop("research_gate_eligible")
        record.pop("rejection_codes")
        record.pop("gate_evidence_sha256")
        record.pop("research_outcome")
    elif legacy_version == "v2":
        record.pop("research_outcome")
    else:
        record.pop("forward_edge_claim")
    legacy_fields = ("schema", "hypothesis_id", "parent_hypothesis_id", "family_id", "outcome",
                     "contract_sha256", "fixture_sha256", "metrics", "critique", "trace_sha256")
    if legacy_version == "v2":
        legacy_fields = legacy_fields[:8] + (
            "research_gate_eligible", "rejection_codes", "gate_evidence_sha256") + legacy_fields[8:]
    elif legacy_version == "v3":
        legacy_fields = legacy_fields[:8] + (
            "research_gate_eligible", "rejection_codes", "gate_evidence_sha256",
            "research_outcome") + legacy_fields[8:]
    content = {key: record[key] for key in legacy_fields}
    content_json = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                              allow_nan=False)
    content_hash = hashlib.sha256(content_json.encode()).hexdigest()
    encoded = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False)
    record_hash = hashlib.sha256(encoded.encode()).hexdigest()
    con.execute("UPDATE research_outcome_archive SET content_sha256=?, record_sha256=?, record_json=?",
                (content_hash, record_hash, encoded))
    con.commit()
    con.close()

    assert created["schema"] == "fb.research-outcome-archive.v4"
    assert archive.verify()


def test_archive_rejects_nonfinite_metrics_and_corrupted_fingerprints(tmp_path) -> None:
    archive = ResearchOutcomeArchive(tmp_path / "archive.sqlite")
    invalid = result()
    invalid["metrics"] = {"net_return": float("nan")}
    with pytest.raises(ValueError, match="finite numbers"):
        archive.archive(invalid, hashlib.sha256(b"fixture").hexdigest())
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        archive.archive(result(), "bad")
