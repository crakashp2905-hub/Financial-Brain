from __future__ import annotations

import json
import sqlite3

import pytest

from financial_brain.agents.research_budget import (
    ResearchBudgetConflict,
    ResearchBudgetError,
    ResearchBudgetLedger,
    REQUEST_SCHEMA,
    _canonical,
    _sha256,
)


def proposal(hypothesis_id: str, family_id: str, mechanism_id: str, *, prior: float = 0.8,
             information: float = 0.8, units: int = 1) -> dict:
    return {
        "hypothesis_id": hypothesis_id,
        "parent_hypothesis_id": f"root-{family_id}",
        "family_id": family_id,
        "mechanism_id": mechanism_id,
        "prior_evidence_strength": prior,
        "expected_information_gain": information,
        "resource_units": units,
        "evidence_refs": [{"source_id": f"evidence-{hypothesis_id}", "sha256": "a" * 64}],
        "evaluation_contract": {
            "baseline_hypothesis_id": "cash-baseline-v1",
            "cost_model_sha256": "b" * 64,
            "data_manifest_sha256": "c" * 64,
            "data_cutoff_utc": "2026-11-01T00:00:00Z",
            "primary_metric": "net_excess_return",
            "minimum_observations": 100,
            "protocol_version": "walk-forward-v1",
        },
    }


def request(plan_id: str, period: str, budget: int, share: float,
            proposals: list[dict]) -> dict:
    return {"schema": REQUEST_SCHEMA, "plan_id": plan_id, "period_id": period,
            "period_budget_units": budget, "max_family_share": share, "proposals": proposals}


def test_underfunded_family_wins_tie_without_using_in_sample_performance(tmp_path) -> None:
    ledger = ResearchBudgetLedger(tmp_path / "allocation.sqlite")
    prior = request("wave-1", "q1", 8, 0.5, [
        proposal("a1", "family-a", "mechanism-a1", units=2),
        proposal("a2", "family-a", "mechanism-a2", units=2),
    ])
    result = ledger.allocate(prior)
    assert result["allocated_this_plan_units"] == 4
    assert {row["hypothesis_id"] for row in result["allocations"]} == {"a1", "a2"}

    next_wave = request("wave-2", "q2", 1, 1.0, [
        proposal("a3", "family-a", "mechanism-a3"),
        proposal("b1", "family-b", "mechanism-b1"),
    ])
    allocation = ledger.allocate(next_wave)
    assert [row["hypothesis_id"] for row in allocation["allocations"]] == ["b1"]
    priorities = {row["hypothesis_id"]: row["priority_score"] for row in allocation["decisions"]}
    assert priorities["b1"] > priorities["a3"]
    assert allocation["policy"]["in_sample_performance_used"] is False
    assert allocation["execution_allowed"] is False
    assert allocation["market_access"] is False
    assert ledger.verify()


def test_family_cap_budget_and_whole_experiment_limits_are_fail_closed(tmp_path) -> None:
    ledger = ResearchBudgetLedger(tmp_path / "allocation.sqlite")
    first = ledger.allocate(request("wave-1", "q1", 4, 0.75, [
        proposal("a1", "family-a", "mechanism-a1", units=2),
        proposal("a2", "family-a", "mechanism-a2", units=2),
        proposal("b1", "family-b", "mechanism-b1", units=3),
    ]))
    assert first["allocated_this_plan_units"] == 2
    reasons = {row["hypothesis_id"]: row["reason"] for row in first["decisions"]}
    assert reasons["a2"] == "family_share_cap_reached"
    assert reasons["b1"] == "insufficient_remaining_budget_for_whole_experiment"

    second = ledger.allocate(request("wave-2", "q1", 4, 0.75, [
        proposal("b2", "family-b", "mechanism-b2", units=2),
    ]))
    assert second["used_before_plan_units"] == 2
    assert second["allocated_this_plan_units"] == 2
    assert second["remaining_after_plan_units"] == 0
    with pytest.raises(ResearchBudgetConflict, match="cannot change"):
        ledger.allocate(request("wave-3", "q1", 5, 0.75, [proposal("c1", "family-c", "m-c")]))


def test_plan_retries_are_idempotent_and_conflicting_reuse_is_rejected(tmp_path) -> None:
    ledger = ResearchBudgetLedger(tmp_path / "allocation.sqlite")
    plan = request("wave-1", "q1", 2, 1.0, [proposal("h1", "family-a", "m1")])
    first = ledger.allocate(plan)
    retry = ledger.allocate(plan)
    assert first["created"] is True
    assert retry["created"] is False
    assert retry["record_sha256"] == first["record_sha256"]
    changed = request("wave-1", "q1", 2, 1.0, [proposal("h1", "family-a", "m1", information=0.7)])
    with pytest.raises(ResearchBudgetConflict, match="different request"):
        ledger.allocate(changed)


def test_hypotheses_and_funded_mechanisms_cannot_be_replayed(tmp_path) -> None:
    ledger = ResearchBudgetLedger(tmp_path / "allocation.sqlite")
    first = ledger.allocate(request("wave-1", "q1", 4, 0.5, [proposal("h1", "family-a", "m1")]))
    assert first["allocated_this_plan_units"] == 1
    repeat = ledger.allocate(request("wave-2", "q2", 4, 1.0, [
        proposal("h1", "family-a", "m2"),
        proposal("h2", "family-a", "m1"),
    ]))
    reasons = {row["hypothesis_id"]: row["reason"] for row in repeat["decisions"]}
    assert reasons["h1"] == "hypothesis_id_was_previously_submitted"
    assert reasons["h2"] == "mechanism_already_funded; register a substantively distinct mechanism"


def test_descendant_cannot_rename_family_and_inherits_trial_and_resource_history(tmp_path) -> None:
    ledger = ResearchBudgetLedger(tmp_path / "allocation.sqlite")
    first = ledger.allocate(request("wave-1", "q1", 4, 1.0,
                                    [proposal("h1", "family-a", "mechanism-1")]))
    assert first["family_trial_counts"] == {"family-a": 1}

    renamed = proposal("h2", "family-renamed", "mechanism-2")
    renamed["parent_hypothesis_id"] = "h1"
    with pytest.raises(ResearchBudgetConflict, match="cannot change its parent's family_id"):
        ledger.allocate(request("wave-2", "q2", 4, 1.0, [renamed]))

    descendant = proposal("h2", "family-a", "mechanism-2")
    descendant["parent_hypothesis_id"] = "h1"
    result = ledger.allocate(request("wave-2", "q2", 4, 1.0, [descendant]))
    decision = result["decisions"][0]
    assert decision["family_id"] == "family-a"
    assert decision["historical_family_trial_count"] == 1
    assert decision["historical_family_resource_units"] == 1
    assert result["family_trial_counts"] == {"family-a": 2}


def test_siblings_cannot_split_one_parent_into_multiple_family_budgets(tmp_path) -> None:
    ledger = ResearchBudgetLedger(tmp_path / "allocation.sqlite")
    first = proposal("h1", "family-a", "mechanism-1")
    second = proposal("h2", "family-b", "mechanism-2")
    first["parent_hypothesis_id"] = second["parent_hypothesis_id"] = "shared-parent"
    with pytest.raises(ResearchBudgetConflict, match="cannot split family_id"):
        ledger.allocate(request("wave-1", "q1", 4, 1.0, [first, second]))


def test_in_sample_metrics_are_not_valid_proposal_fields(tmp_path) -> None:
    invalid = proposal("h1", "family-a", "m1")
    invalid["in_sample_sharpe"] = 99.0
    ledger = ResearchBudgetLedger(tmp_path / "allocation.sqlite")
    with pytest.raises(ResearchBudgetError, match="exactly the supported"):
        ledger.allocate(request("wave-1", "q1", 2, 1.0, [invalid]))
    assert not (tmp_path / "allocation.sqlite").exists()


def test_family_share_must_allow_at_least_one_whole_unit(tmp_path) -> None:
    with pytest.raises(ResearchBudgetError, match="at least one whole"):
        ResearchBudgetLedger(tmp_path / "allocation.sqlite").allocate(
            request("wave-1", "q1", 2, 0.4, [proposal("h1", "family-a", "m1")])
        )
    assert not (tmp_path / "allocation.sqlite").exists()


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(prior_evidence_strength=0.49),
    lambda p: p.update(expected_information_gain=0),
    lambda p: p["evaluation_contract"].pop("data_cutoff_utc"),
    lambda p: p["evidence_refs"][0].update(sha256="bad"),
])
def test_proposals_need_promising_source_linked_preregistered_evidence(tmp_path, mutation) -> None:
    item = proposal("h1", "family-a", "m1")
    mutation(item)
    with pytest.raises(ResearchBudgetError):
        ResearchBudgetLedger(tmp_path / "allocation.sqlite").allocate(
            request("wave-1", "q1", 2, 1.0, [item])
        )


def test_ledger_rejects_mutation_and_detects_tampering(tmp_path) -> None:
    path = tmp_path / "allocation.sqlite"
    ledger = ResearchBudgetLedger(path)
    ledger.allocate(request("wave-1", "q1", 2, 1.0, [proposal("h1", "family-a", "m1")]))
    with sqlite3.connect(path) as con:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute("UPDATE research_budget_plans SET plan_id='rewritten'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute("DELETE FROM research_budget_plans")
        con.execute("DROP TRIGGER research_budget_plans_no_update")
        row = con.execute("SELECT record_json FROM research_budget_plans").fetchone()
        record = json.loads(row[0])
        record["report"]["allocated_this_plan_units"] = 999
        record["record_sha256"] = _sha256(
            _canonical({key: value for key, value in record.items()
                        if key not in {"record_sha256", "previous_sha256"}})
            + "\nprevious=" + record["previous_sha256"]
        )
        con.execute("UPDATE research_budget_plans SET record_sha256=?, record_json=?",
                    (record["record_sha256"], _canonical(record)))
    assert ledger.verify() is False
    with pytest.raises(ResearchBudgetError, match="semantics mismatch"):
        ledger.allocate(request("wave-2", "q1", 2, 1.0, [proposal("h2", "family-a", "m2")]))


def test_cli_writes_verified_allocation_report_and_is_idempotent(capsys, tmp_path) -> None:
    from financial_brain.cli import main

    source = tmp_path / "request.json"
    ledger = tmp_path / "allocation.sqlite"
    report_path = tmp_path / "report.json"
    source.write_text(json.dumps(request("wave-1", "q1", 2, 1.0, [proposal("h1", "family-a", "m1")])),
                      encoding="utf-8")
    argv = ["research-campaign", "allocate-budget", "--request", str(source),
            "--ledger", str(ledger), "--output", str(report_path)]
    assert main(argv) == 0
    first = json.loads(report_path.read_text(encoding="utf-8"))
    assert first["created"] is True
    assert first["ledger_verified"] is True
    assert first["allocated_this_plan_units"] == 1
    assert main(argv) == 0
    retry = json.loads(report_path.read_text(encoding="utf-8"))
    assert retry["created"] is False
    assert retry["record_sha256"] == first["record_sha256"]
    assert capsys.readouterr().err == ""


def test_checked_in_budget_example_runs_as_planning_only(capsys, tmp_path) -> None:
    from pathlib import Path

    from financial_brain.cli import main

    example = Path("docs/research/examples/research-budget-allocation.v1.json")
    assert main(["research-campaign", "allocate-budget", "--request", str(example),
                 "--ledger", str(tmp_path / "example.sqlite")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["allocated_this_plan_units"] <= report["period_budget_units"]
    assert report["execution_allowed"] is False
    assert report["historical_coverage_claimed_complete"] is False
    assert report["ledger_verified"] is True
