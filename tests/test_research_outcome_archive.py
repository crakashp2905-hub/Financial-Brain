from __future__ import annotations

import hashlib
import sqlite3

import pytest

from financial_brain.agents.research_campaign import Campaign, Candidate, seal_contract
from financial_brain.agents.research_outcome_archive import ArchiveConflict, ResearchOutcomeArchive


def result(outcome: str = "NO_EDGE_FOUND") -> dict:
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


def test_rejected_outcome_is_archived_but_review_request_is_not(tmp_path) -> None:
    archive = ResearchOutcomeArchive(tmp_path / "archive.sqlite")
    archive.archive(result("REJECTED"), hashlib.sha256(b"fixture").hexdigest())
    with pytest.raises(ValueError, match="only NO_EDGE_FOUND and REJECTED"):
        archive.archive(result("REVIEW_REQUESTED"), hashlib.sha256(b"fixture").hexdigest())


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


def test_archive_rejects_nonfinite_metrics_and_corrupted_fingerprints(tmp_path) -> None:
    archive = ResearchOutcomeArchive(tmp_path / "archive.sqlite")
    invalid = result()
    invalid["metrics"] = {"net_return": float("nan")}
    with pytest.raises(ValueError, match="finite numbers"):
        archive.archive(invalid, hashlib.sha256(b"fixture").hexdigest())
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        archive.archive(result(), "bad")
