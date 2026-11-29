from __future__ import annotations

import json

from financial_brain.cli import main
from financial_brain.agents.research_campaign import Candidate, seal_contract


FIXTURE = "docs/research/examples/campaign-rehearsal.v1.json"


def test_campaign_cli_runs_fixture_only_and_emits_verified_denial_trace(capsys) -> None:
    assert main(["research-campaign", "rehearse", "--fixture", FIXTURE]) == 0
    report = json.loads(capsys.readouterr().out)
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
        "CONTEXT_READ", "ACTION_DENIED", "CANDIDATE_PROPOSED", "FIXTURE_EVALUATED"
    }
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


def test_campaign_fixture_contract_is_sealed() -> None:
    payload = json.loads(open(FIXTURE, encoding="utf-8").read())
    candidate = Candidate(**payload["candidate"])
    assert payload["fixture"]["contract_sha256"] == seal_contract(candidate.evaluation_contract)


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
