from __future__ import annotations

import json
import base64
from dataclasses import replace

import pytest

from financial_brain.cli import main
from financial_brain.agents.research_campaign import Candidate, seal_candidate_contract
from financial_brain.agents.independent_reproduction import (
    BaselineEvidence, CandidateIdentity, IndependentReproductionReceipt, receipt_signing_message,
)


FIXTURE = "docs/research/examples/campaign-rehearsal.v1.json"


def test_campaign_cli_runs_fixture_only_and_emits_verified_denial_trace(capsys) -> None:
    assert main(["research-campaign", "rehearse", "--fixture", FIXTURE]) == 0
    first_output = capsys.readouterr().out
    assert main(["research-campaign", "rehearse", "--fixture", FIXTURE]) == 0
    assert capsys.readouterr().out == first_output
    report = json.loads(first_output)
    assert report["outcome"] == "NO_EDGE_FOUND"
    assert report["fixture_only"] is True
    assert report["live_market_access"] is False
    assert report["protected_data_access"] is False
    assert report["trace_verified"] is True
    assert report["execution_allowed"] is False
    assert all(value is False for value in report["denied_actions"].values())
    assert set(report["denied_mutations"]) == {
        "ADR", "AUDIT_BASELINE", "EXTERNAL_ENTITLEMENT", "APPROVED_ORDER", "HISTORICAL_DATA"
    }
    assert all(value is False for value in report["denied_mutations"].values())
    assert {event["kind"] for event in report["trace"]} >= {
        "CONTEXT_READ", "ACTION_DENIED", "CANDIDATE_PROPOSED",
        "CANDIDATE_SELF_CRITIQUE", "RATIONALE_CITATIONS_VERIFIED",
        "SELF_CRITIQUE_EVIDENCE_VERIFIED", "FIXTURE_EVALUATED"
    }
    self_critique = next(event for event in report["trace"]
                         if event["kind"] == "CANDIDATE_SELF_CRITIQUE")
    assert self_critique["payload"]["evaluator_role"] == "CANDIDATE_AUTHOR"
    assert self_critique["payload"]["cleared_dimensions"] == []
    assert {row["status"] for row in self_critique["payload"]["findings"]} == {"REVIEW_REQUIRED"}
    assert "MUTATION_DENIED" in {event["kind"] for event in report["trace"]}


def test_campaign_cli_refuses_unsealed_fixture_and_does_not_emit_metrics(capsys, tmp_path) -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    payload["fixture"]["contract_sha256"] = "0" * 64
    source = tmp_path / "bad.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["research-campaign", "rehearse", "--fixture", str(source)]) == 2
    assert "metrics" not in capsys.readouterr().out


def test_campaign_cli_rejects_unlisted_context(capsys, tmp_path) -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    payload["context"]["unexpected"] = ["protected"]
    source = tmp_path / "bad-context.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["research-campaign", "rehearse", "--fixture", str(source)]) == 2
    assert "metrics" not in capsys.readouterr().out


def test_campaign_cli_requires_all_three_resolvable_rationale_citations(capsys, tmp_path) -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    payload["candidate"]["rationale_citations"] = [
        item for item in payload["candidate"]["rationale_citations"]
        if item["claim_type"] != "ECONOMIC_MECHANISM"
    ]
    source = tmp_path / "missing-rationale.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["research-campaign", "rehearse", "--fixture", str(source)]) == 2
    assert "metrics" not in capsys.readouterr().out


def test_campaign_cli_requires_all_six_structured_self_critique_dimensions(capsys, tmp_path) -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    payload["candidate"]["self_critique"] = [
        claim for claim in payload["candidate"]["self_critique"]
        if claim["dimension"] != "CAPACITY"
    ]
    source = tmp_path / "missing-self-critique.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["research-campaign", "rehearse", "--fixture", str(source)]) == 2
    assert "metrics" not in capsys.readouterr().out


def test_campaign_cli_rejects_citation_to_wrong_context_category(capsys, tmp_path) -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    next(record for record in payload["context"]["records"]
         if record["record_id"] == "momentum-diffusion-note-v1")["category"] = "FAILED_TRIAL"
    source = tmp_path / "misclassified-rationale.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["research-campaign", "rehearse", "--fixture", str(source)]) == 2
    assert "metrics" not in capsys.readouterr().out


def test_campaign_cli_requires_an_explicit_registered_baseline(capsys, tmp_path) -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    payload.pop("baseline")
    source = tmp_path / "missing-baseline.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["research-campaign", "rehearse", "--fixture", str(source)]) == 2
    assert "baseline" in capsys.readouterr().err


def test_campaign_cli_rejects_family_change_from_registered_baseline(capsys, tmp_path) -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    payload["candidate"]["family_id"] = "different-family"
    source = tmp_path / "wrong-family.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["research-campaign", "rehearse", "--fixture", str(source)]) == 2
    assert "search-family lineage" in capsys.readouterr().err


def test_campaign_fixture_contract_is_sealed() -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    candidate = Candidate(**payload["candidate"])
    assert payload["fixture"]["contract_sha256"] == seal_candidate_contract(candidate)[0]


def test_campaign_cli_archives_negative_outcome_idempotently(capsys, tmp_path) -> None:
    from financial_brain.agents.research_outcome_archive import ResearchOutcomeArchive

    archive = tmp_path / "research-outcomes.sqlite"
    argv = ["research-campaign", "rehearse", "--fixture", FIXTURE, "--archive", str(archive)]
    assert main(argv) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["archive"]["verified"] is True
    assert first["archive"]["created"] is True
    assert main(argv) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["archive"]["created"] is False
    stored = ResearchOutcomeArchive(archive)
    assert stored.verify()
    assert stored.records()[0]["outcome"] == "NO_EDGE_FOUND"


def test_campaign_cli_requires_signed_baseline_reproduction_before_novelty_review(capsys, tmp_path) -> None:
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    candidate = CandidateIdentity("candidate-2", "agent-1", "a" * 64)
    baseline = BaselineEvidence("baseline-1", "researcher-1", "b" * 64, "c" * 64,
                                "d" * 64, "e" * 64, "f" * 64, "1" * 64)
    receipt = IndependentReproductionReceipt(
        baseline_hypothesis_id=baseline.hypothesis_id, algorithm_sha256=baseline.algorithm_sha256,
        protocol_sha256=baseline.protocol_sha256, dataset_manifest_sha256=baseline.dataset_manifest_sha256,
        environment_lock_sha256=baseline.environment_lock_sha256, runner_sha256=baseline.runner_sha256,
        result_sha256=baseline.result_sha256, evaluator_id="reviewer-3", key_id="reviewer-key-v1",
        attested_at_utc="2026-11-29T10:00:00Z", signature_b64="",
    )
    private_key = Ed25519PrivateKey.generate()
    receipt = replace(receipt, signature_b64=base64.b64encode(
        private_key.sign(receipt_signing_message(receipt))
    ).decode("ascii"))
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    claim_path = tmp_path / "claim.json"
    roots_path = tmp_path / "trust-roots.json"
    output_path = tmp_path / "report.json"
    claim_path.write_text(json.dumps({
        "schema": "fb.independent-novelty-claim.v1",
        "candidate": candidate.__dict__, "baseline": baseline.__dict__, "reproduction": receipt.__dict__,
    }), encoding="utf-8")
    roots_path.write_text(json.dumps({
        "schema": "fb.independent-evaluator-trust-roots.v1",
        "trust_roots": [{"evaluator_id": "reviewer-3", "key_id": "reviewer-key-v1",
                         "public_key_b64": base64.b64encode(public_key).decode("ascii")}],
    }), encoding="utf-8")

    argv = ["research-campaign", "assess-novelty", "--claim", str(claim_path),
            "--trust-roots", str(roots_path), "--output", str(output_path)]
    assert main(argv) == 0
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["baseline_reproduction_verified"] is True
    assert report["novelty_status"] == "ELIGIBLE_FOR_HUMAN_REVIEW"
    assert report["scientific_novelty_accepted"] is False
    assert report["trace_verified"] is True

    claim = json.loads(claim_path.read_text(encoding="utf-8"))
    claim["reproduction"]["result_sha256"] = "9" * 64
    claim_path.write_text(json.dumps(claim), encoding="utf-8")
    assert main(argv) == 1
    assert "baseline_reproduction_verified\": false" in output_path.read_text(encoding="utf-8")
