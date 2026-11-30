import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json

import pytest

from financial_brain.research.strategy_baselines import (
    BaselineKind,
    BaselineRegistrationError,
    BaselineTrialLedger,
    CandidateCostEstimate,
    build_baseline_suite,
)
from financial_brain.research.strategy_budget import SearchLimits, StrategyBudgetError
from test_strategy_grammar import _grammar


def _admission_kwargs(**overrides):
    values = {
        "search_limits": SearchLimits(16, 8, 2, 100, 0.5),
        "generation_size": 1,
        "population_size": 1,
        "mutations_for_parent": 0,
        "evaluations_to_date": 0,
        "planned_portfolio_turnover_fraction": 0.25,
    }
    values.update(overrides)
    return values


def _manifest_kwargs(**overrides):
    values = {
        "raw_researcher_prompt": "Study a point-in-time five-session momentum hypothesis.",
        "parent_ids": ("parent-trial-1", "parent-trial-2"),
        "economic_rationale": "Gradual investor response may persist over the preregistered horizon.",
        "cost_estimate": CandidateCostEstimate(
            "d" * 64, "e" * 64, "conservative source-bound paper estimate", 100_000.0,
            (("brokerage", 1.0), ("exchange_transaction", 1.0), ("regulatory", 0.5),
             ("taxes", 1.0), ("spread", 1.0), ("slippage", 1.0), ("market_impact", 1.0)),
            8.0,
        ),
    }
    values.update(overrides)
    return values


def test_every_semantic_candidate_gets_the_same_complete_predeclared_null_suite():
    grammar = _grammar()
    equivalent_label = replace(grammar, strategy_id="other-name", version="42")

    suite = build_baseline_suite(grammar, cost_schedule_bundle_sha256="d" * 64,
                                 **_admission_kwargs())
    repeated = build_baseline_suite(equivalent_label, cost_schedule_bundle_sha256="d" * 64,
                                    **_admission_kwargs())

    assert {row.kind for row in suite.baselines} == set(BaselineKind)
    assert suite.sha256() == repeated.sha256()
    random_null = next(row for row in suite.baselines if row.kind is BaselineKind.MATCHED_RANDOM_TIMING)
    assert random_null.random_seed == int(suite.semantic_trial_sha256[:16], 16)
    assert all(row.horizon_bars == grammar.forecast_horizon_bars for row in suite.baselines)
    assert all("venues" in dict(row.matching_contract) for row in suite.baselines)
    assert suite.candidate_budget.planned_portfolio_turnover_fraction == 0.25

    higher_turnover = build_baseline_suite(
        grammar, cost_schedule_bundle_sha256="d" * 64,
        **_admission_kwargs(planned_portfolio_turnover_fraction=0.3),
    )
    assert suite.sha256() != higher_turnover.sha256()


def test_append_only_ledger_requires_registration_before_authorized_result(tmp_path):
    times = iter((datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC)))
    ledger = BaselineTrialLedger(tmp_path / "baseline.sqlite", clock=lambda: next(times))
    try:
        suite, registration_hash = ledger.register_candidate(
            _grammar(), candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
            **_admission_kwargs(), **_manifest_kwargs(),
        )
        manifest = ledger.read_candidate_manifest(suite.semantic_trial_sha256)
        assert manifest["raw_researcher_prompt"] == "Study a point-in-time five-session momentum hypothesis."
        assert manifest["generated_code_sha256"] == "c" * 64
        assert manifest["generated_ast"] == json.loads(_grammar().canonical_json())
        assert manifest["parent_ids"] == ["parent-trial-1", "parent-trial-2"]
        assert manifest["economic_rationale"]
        assert manifest["cost_estimate"]["cost_schedule_bundle_sha256"] == "d" * 64
        permit = ledger.authorize_outcome_access(suite.semantic_trial_sha256)
        result_event = ledger.record_outcome_result(permit, result_sha256="d" * 64)

        assert len(registration_hash) == len(result_event) == 64
        assert permit.registration_event_hash == registration_hash
        assert permit.authorized_at > datetime(2026, 1, 1, tzinfo=UTC)
        assert ledger.verify_chain()
        with pytest.raises(BaselineRegistrationError, match="already registered"):
            ledger.register_candidate(
                _grammar(), candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
                **_admission_kwargs(), **_manifest_kwargs(),
            )
    finally:
        ledger.close()


def test_unregistered_or_same_clock_outcome_access_is_rejected(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    before_registration = BaselineTrialLedger(tmp_path / "empty.sqlite", clock=lambda: start)
    try:
        with pytest.raises(BaselineRegistrationError, match="must be registered"):
            before_registration.authorize_outcome_access("a" * 64)
    finally:
        before_registration.close()

    same_time_ledger = BaselineTrialLedger(tmp_path / "same-time.sqlite", clock=lambda: start)
    try:
        suite, _ = same_time_ledger.register_candidate(
            _grammar(), candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
            **_admission_kwargs(), **_manifest_kwargs(),
        )
        with pytest.raises(BaselineRegistrationError, match="strictly after"):
            same_time_ledger.authorize_outcome_access(suite.semantic_trial_sha256)
    finally:
        same_time_ledger.close()


def test_candidate_cannot_enter_preregistered_trial_pool_above_turnover_budget(tmp_path):
    ledger = BaselineTrialLedger(tmp_path / "over-budget.sqlite",
                                 clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    try:
        with pytest.raises(StrategyBudgetError, match="portfolio turnover budget"):
            ledger.register_candidate(
                _grammar(), candidate_code_sha256="c" * 64,
                cost_schedule_bundle_sha256="d" * 64,
                **_admission_kwargs(planned_portfolio_turnover_fraction=0.51),
                **_manifest_kwargs(),
            )
        assert ledger.verify_chain()
    finally:
        ledger.close()


def test_research_manifest_survives_reopen_and_binds_all_requested_fields(tmp_path):
    path = tmp_path / "manifest.sqlite"
    ledger = BaselineTrialLedger(path, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    suite, _ = ledger.register_candidate(
        _grammar(), candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
        **_admission_kwargs(), **_manifest_kwargs(),
    )
    ledger.close()

    reopened = BaselineTrialLedger(path)
    try:
        manifest = reopened.read_candidate_manifest(suite.semantic_trial_sha256)
        assert manifest["raw_researcher_prompt"]
        assert manifest["generated_ast"]
        assert manifest["parent_ids"]
        assert manifest["generated_code_sha256"] == "c" * 64
        assert manifest["economic_rationale"]
        assert manifest["cost_estimate"]
        assert reopened.verify_chain()
    finally:
        reopened.close()


def test_result_permit_is_ledger_bound_and_hash_chain_detects_tampering(tmp_path):
    current = [datetime(2026, 1, 1, tzinfo=UTC)]
    def clock():
        value = current[0]
        current[0] += timedelta(seconds=1)
        return value

    path = tmp_path / "tamper.sqlite"
    ledger = BaselineTrialLedger(path, clock=clock)
    suite, _ = ledger.register_candidate(
        _grammar(), candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
        **_admission_kwargs(), **_manifest_kwargs(),
    )
    permit = ledger.authorize_outcome_access(suite.semantic_trial_sha256)
    ledger.close()

    other = BaselineTrialLedger(tmp_path / "other.sqlite", clock=clock)
    try:
        with pytest.raises(BaselineRegistrationError, match="not present"):
            other.record_outcome_result(permit, result_sha256="d" * 64)
    finally:
        other.close()

    connection = sqlite3.connect(path)
    connection.execute("UPDATE baseline_trial_events SET payload_json=payload_json || ' '")
    connection.commit()
    connection.close()
    audit = BaselineTrialLedger(path, clock=clock)
    try:
        assert not audit.verify_chain()
    finally:
        audit.close()
