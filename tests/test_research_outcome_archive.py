from __future__ import annotations

import hashlib
import base64
import sqlite3

import pytest

from financial_brain.agents.research_campaign import (
    Campaign, Candidate, CandidateCitation, SelfCritiqueClaim,
    seal_candidate_contract,
)
from financial_brain.agents.independent_evaluation import EvaluationTrustRoot, FixtureOnlyEvaluator
from financial_brain.agents.research_context import ResearchContextCatalog, ResearchContextRecord
from financial_brain.agents.research_outcome_archive import ArchiveConflict, ResearchOutcomeArchive
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _rehearse(campaign: Campaign, candidate: Candidate, fixture: dict) -> dict:
    private_key = Ed25519PrivateKey.from_private_bytes(
        hashlib.sha256(b"deterministic research outcome archive test evaluator").digest()
    )
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    evaluator_id, key_id = "independent-archive-evaluator", "archive-evaluation-key"
    evaluator = FixtureOnlyEvaluator(
        fixture, evaluator_id=evaluator_id, key_id=key_id, signing_key=private_key,
        attested_at_utc="2026-11-29T07:00:01Z",
    )
    trust_roots = {(evaluator_id, key_id): EvaluationTrustRoot(
        evaluator_id, key_id, base64.b64encode(public_key).decode("ascii"),
    )}
    return campaign.rehearse(
        candidate, evaluator, trust_roots, sealed_at_utc="2026-11-29T07:00:00Z",
    )


def result(outcome: str = "NO_EDGE_FOUND") -> dict:
    summaries = {
        "fixture-v1": ("DATASET_CATALOG", "Fixture data", "Point-in-time fixture bars.",
                       "2026-11-01T00:00:00Z"),
        "mechanism-v1": ("ECONOMIC_RESEARCH", "Mechanism", "Gradual information diffusion.", None),
        "failed-v1": ("FAILED_TRIAL", "Failed prior", "Prior baseline omitted liquidity filtering.", None),
        "cost-v1": ("RESEARCH_NOTE", "Costs", "Fixed fees exclude impact tails.", None),
        "search-v1": ("RESEARCH_NOTE", "Search", "Full family trial counts are not provided.", None),
    }
    catalog = ResearchContextCatalog(tuple(
        ResearchContextRecord(
            record_id=record_id, category=category, title=title, summary=summary,
            source_ref="tests/test_research_outcome_archive.py",
            content_sha256=hashlib.sha256(summary.encode()).hexdigest(),
            available_at_utc=available_at,
        )
        for record_id, (category, title, summary, available_at) in summaries.items()
    ))
    candidate = Candidate(
        hypothesis_id="child-1", parent_hypothesis_id="parent-1", family_id="family-1",
        author_id="archive-agent",
        title="negative fixture finding", proposal="sealed fixture proposal",
        data_availability="point-in-time fixture", mechanism="fixed mechanism",
        distinction_from_failures="different from baseline",
        evaluation_contract={"dataset": "fixture-v1", "costs": "costs-v1"},
        rationale_citations=(
            CandidateCitation("DATA_AVAILABILITY", "fixture-v1"),
            CandidateCitation("ECONOMIC_MECHANISM", "mechanism-v1"),
            CandidateCitation("FAILED_VERSION_DIFFERENCE", "failed-v1", "Adds liquidity filtering."),
        ),
        self_critique=(
            SelfCritiqueClaim("LOOKAHEAD", "Availability is point-in-time; universe history remains unverified.", ("fixture-v1",)),
            SelfCritiqueClaim("COSTS", "Fixed costs omit market-impact tails.", ("cost-v1",)),
            SelfCritiqueClaim("MULTIPLE_TESTING", "Full family search counts are missing.", ("search-v1",)),
            SelfCritiqueClaim("SURVIVORSHIP", "Delisted universe completeness remains unverified.", ("fixture-v1",)),
            SelfCritiqueClaim("CAPACITY", "Fixture depth does not establish capacity.", ("cost-v1",)),
            SelfCritiqueClaim("NOVELTY", "The cited failed version omitted liquidity filtering.", ("failed-v1",)),
        ),
    )
    campaign = Campaign(
        context_catalog=catalog,
        allowed_context={"archive-fixture-catalog": tuple(summaries)},
    )
    campaign.register_baseline_hypothesis("parent-1", "family-1")
    value = _rehearse(campaign, candidate, {
        "contract_sha256": seal_candidate_contract(candidate)[0],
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
