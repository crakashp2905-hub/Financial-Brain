import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import json

import pytest

from financial_brain.research.strategy_baselines import (
    BaselineKind,
    BaselineRegistrationError,
    BaselineTrialLedger,
    CandidateCostEstimate,
    OutcomeDisposition,
    build_baseline_suite,
    _family_budget_metadata,
)
from financial_brain.research.strategy_budget import SearchLimits, StrategyBudgetError, strategy_family_sha256
from financial_brain.research.strategy_redundancy import FeatureSeries, analyze_strategy_redundancy
from financial_brain.research.strategy_interpreter import FeaturePoint
from financial_brain.research.strategy_preregistration import ProtectedBacktestSpec
from financial_brain.research.strategy_identity import semantic_strategy_sha256
from financial_brain.research.strategy_hypothesis_audit import (
    HypothesisTestabilitySpec,
    MarketDataAssetEvidence,
    RequiredMarketData,
    TestabilityStatus as AuditStatus,
    audit_hypothesis_testability,
)
from financial_brain.research.strategy_idea_proposal import (
    AvailabilityClock,
    AvailabilityStatus,
    CapacityEstimate,
    FeatureAvailability,
    FalsificationComparison,
    FalsificationPlan,
    IdeaProposal,
    ProposalMaterial,
    ProposalMaterialKind,
    ResearchDesk,
)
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


def _manifest_kwargs(grammar=None, **overrides):
    candidate = grammar or _grammar()
    start = datetime(2025, 12, 31, 9, 15, tzinfo=UTC)
    series = FeatureSeries(candidate.feature_transforms[0].output_id,
                           tuple(FeaturePoint(1 + index, start + timedelta(minutes=index))
                                 for index in range(6)), "f" * 64)
    redundancy = analyze_strategy_redundancy(
        candidate, (series,), decision_at=series.points[-1].available_at,
        correlation_threshold=0.95, minimum_observations=3,
    )
    required_data = RequiredMarketData(
        "daily-price", "NSE", "cash-equity-eod", ("open", "high", "low", "close", "volume"),
        "1d", date(2026, 1, 1), date(2026, 12, 31), 0.9,
    )
    testability_spec = HypothesisTestabilitySpec(
        candidate.candidate_hypothesis_id, "NSE", (required_data,), False,
    )
    data_asset = MarketDataAssetEvidence(
        "test-eod", "NSE", "cash-equity-eod", ("open", "high", "low", "close", "volume"),
        "1d", date(2026, 1, 1), date(2026, 12, 31), 1.0, "b" * 64, True,
    )
    testability = audit_hypothesis_testability(
        candidate, testability_spec, dataset_manifest_sha256="a" * 64,
        data_assets=(data_asset,),
    )
    primary = next(row for row in candidate.economic_hypotheses
                   if row.hypothesis_id == candidate.candidate_hypothesis_id)
    idea_proposal = IdeaProposal(
        "proposal-fixture", primary.hypothesis_id, primary.mechanism_statement, primary.category,
        (FeatureAvailability("close", "cash-equity-eod", "1d", AvailabilityStatus.AVAILABLE,
                             AvailabilityClock.BAR_END_TIME, 90.0, 120.0, "c" * 64),),
        CapacityEstimate(500_000.0, 0.01, candidate.forecast_horizon_bars,
                         "explicit test fixture estimate", "e" * 64),
        ResearchDesk.SWING,
        FalsificationPlan(primary.falsifying_test, "net_return_after_costs",
                          FalsificationComparison.LTE, 0.0, 20, True, "f" * 64),
        start,
        (ProposalMaterial("candidate-fixture", ProposalMaterialKind.SELF_GENERATED_CANDIDATE,
                          candidate.sha256()),),
    )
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
        "redundancy_report": redundancy,
        "backtest_spec": ProtectedBacktestSpec(
            semantic_strategy_sha256(candidate), candidate.sha256(), "a" * 64, "b" * 64,
            "c" * 64, "f" * 64, "e" * 64, "d" * 64,
            datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC),
            20261130, ("net_return", "max_drawdown", "turnover"),
        ),
        "hypothesis_testability": testability,
        "idea_proposal": idea_proposal,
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
    times = iter((datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC),
                  datetime(2026, 1, 1, 0, 0, 2, tzinfo=UTC)))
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
        assert manifest["redundancy_report"]["effective_idea_count"] == 1
        assert manifest["hypothesis_testability_report"]["status"] == "TESTABLE"
        assert manifest["idea_proposal"]["hypothesis_id"] == _grammar().candidate_hypothesis_id
        assert manifest["idea_proposal"]["return_evidence"] == "NOT_PROVIDED_BY_PROPOSAL_MATERIALS"
        assert all(row["evidence_role"] == "PROPOSAL_ONLY"
                   for row in manifest["idea_proposal"]["proposal_materials"])
        ledger.authorize_protected_backtest(suite.semantic_trial_sha256)
        permit = ledger.authorize_outcome_access(suite.semantic_trial_sha256)
        result_event = ledger.record_outcome_result(
            permit, result_sha256="d" * 64, outcome_disposition=OutcomeDisposition.FAILED,
        )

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


def test_failed_family_trial_consumes_frozen_generation_budget(tmp_path):
    current = [datetime(2026, 1, 1, tzinfo=UTC)]

    def clock():
        value = current[0]
        current[0] += timedelta(seconds=1)
        return value

    grammar = _grammar()
    limits = SearchLimits(16, 8, 2, 100, 0.5, max_candidates_per_family=4)
    ledger = BaselineTrialLedger(tmp_path / "family-budget.sqlite", clock=clock)
    try:
        first, _ = ledger.register_candidate(
            grammar, candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
            **_admission_kwargs(search_limits=limits), **_manifest_kwargs(grammar),
        )
        ledger.authorize_protected_backtest(first.semantic_trial_sha256)
        permit = ledger.authorize_outcome_access(first.semantic_trial_sha256)
        ledger.record_outcome_result(
            permit, result_sha256="e" * 64, outcome_disposition=OutcomeDisposition.FAILED,
        )
        assert json.loads(ledger._con.execute(
            "SELECT payload_json FROM baseline_trial_events WHERE event_type='OUTCOME_RESULT_RECORDED'"
        ).fetchone()[0])["outcome_disposition"] == "FAILED"
        changed_candidate = replace(
            grammar,
            event_trigger=replace(grammar.event_trigger, threshold=grammar.event_trigger.threshold + 0.1),
        )
        increased_limits = SearchLimits(16, 8, 2, 200, 0.5, max_candidates_per_family=4)
        with pytest.raises(BaselineRegistrationError, match="global search evaluation budget is frozen"):
            ledger.register_candidate(
                changed_candidate, candidate_code_sha256="f" * 64, cost_schedule_bundle_sha256="d" * 64,
                **_admission_kwargs(search_limits=increased_limits, evaluations_to_date=1),
                **_manifest_kwargs(changed_candidate),
            )
        with pytest.raises(BaselineRegistrationError, match="global search budget history"):
            ledger.register_candidate(
                changed_candidate, candidate_code_sha256="f" * 64, cost_schedule_bundle_sha256="d" * 64,
                **_admission_kwargs(search_limits=limits, evaluations_to_date=0),
                **_manifest_kwargs(changed_candidate),
            )
        with pytest.raises(StrategyBudgetError, match="family candidate budget"):
            ledger.register_candidate(
                changed_candidate, candidate_code_sha256="f" * 64, cost_schedule_bundle_sha256="d" * 64,
                **_admission_kwargs(search_limits=limits, evaluations_to_date=1, generation_size=4),
                **_manifest_kwargs(changed_candidate),
            )
        new_family = replace(grammar, economic_hypotheses=(
            replace(grammar.economic_hypotheses[0], mechanism_statement="A materially distinct test mechanism."),
        ), event_trigger=replace(grammar.event_trigger, threshold=grammar.event_trigger.threshold + 0.2))
        new_family_limits = SearchLimits(8, 4, 1, 100, 0.4, max_candidates_per_family=3)
        with pytest.raises(BaselineRegistrationError, match="global search evaluation budget is frozen"):
            ledger.register_candidate(
                new_family, candidate_code_sha256="a" * 64, cost_schedule_bundle_sha256="d" * 64,
                **_admission_kwargs(search_limits=increased_limits, evaluations_to_date=1),
                **_manifest_kwargs(new_family),
            )
        second_family, _ = ledger.register_candidate(
            new_family, candidate_code_sha256="a" * 64, cost_schedule_bundle_sha256="d" * 64,
            **_admission_kwargs(search_limits=new_family_limits, evaluations_to_date=1),
            **_manifest_kwargs(new_family),
        )
        assert second_family.semantic_trial_sha256 != first.semantic_trial_sha256
        assert ledger.verify_chain()
    finally:
        ledger.close()


def test_legacy_candidate_manifest_reconstructs_family_budget_without_resetting(tmp_path):
    grammar = _grammar()
    legacy_payload = {
        "research_manifest": {"generated_ast": json.loads(grammar.canonical_json())},
        "baseline_suite": {"candidate_budget": {
            "search_limits": {
                "max_population_size": 16,
                "max_generation_size": 8,
                "max_mutations_per_parent": 2,
                "max_total_evaluations": 100,
                "maximum_portfolio_turnover_fraction_per_session": 0.5,
            },
            "generation_size": 1,
            "population_size": 1,
            "mutations_for_parent": 0,
            "evaluations_to_date": 0,
        }},
    }
    budget, derived = _family_budget_metadata(legacy_payload)
    assert derived is True
    assert budget["candidate_family_sha256"] == strategy_family_sha256(_grammar())
    assert budget["candidate_evaluation_charge"] == 1
    assert budget["frozen_search_limits"]["max_candidates_per_family"] == 100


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
        with pytest.raises(BaselineRegistrationError, match="must follow preregistration"):
            same_time_ledger.authorize_protected_backtest(suite.semantic_trial_sha256)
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
        assert manifest["redundancy_report"]["effective_idea_count"] == 1
        assert reopened.verify_chain()
    finally:
        reopened.close()


def test_outcome_access_fails_closed_when_redundancy_report_is_incomplete(tmp_path):
    grammar = _grammar()
    start = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    incomplete = analyze_strategy_redundancy(
        grammar, (), decision_at=start, correlation_threshold=0.95, minimum_observations=3,
    )
    ledger = BaselineTrialLedger(tmp_path / "incomplete.sqlite",
                                 clock=lambda: start + timedelta(minutes=10))
    try:
        suite, _ = ledger.register_candidate(
            grammar, candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
            **_admission_kwargs(), **_manifest_kwargs(grammar, redundancy_report=incomplete),
        )
        with pytest.raises(BaselineRegistrationError, match="coverage is incomplete"):
            ledger.authorize_protected_backtest(suite.semantic_trial_sha256)
    finally:
        ledger.close()


def test_protected_backtest_is_blocked_when_primary_hypothesis_is_not_testable(tmp_path):
    grammar = _grammar()
    good = _manifest_kwargs(grammar)["hypothesis_testability"]
    assert good.status is AuditStatus.TESTABLE
    unavailable = audit_hypothesis_testability(
        grammar, good.specification, dataset_manifest_sha256="a" * 64, data_assets=(),
    )
    assert unavailable.status is AuditStatus.NOT_TESTABLE
    start = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    ledger = BaselineTrialLedger(tmp_path / "unavailable.sqlite",
                                 clock=lambda: start + timedelta(minutes=30))
    try:
        suite, _ = ledger.register_candidate(
            grammar, candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
            **_admission_kwargs(), **_manifest_kwargs(grammar, hypothesis_testability=unavailable),
        )
        with pytest.raises(BaselineRegistrationError, match="hypothesis is NOT_TESTABLE"):
            ledger.authorize_protected_backtest(suite.semantic_trial_sha256)
    finally:
        ledger.close()


def test_outcome_access_fails_closed_for_redundant_momentum_filters(tmp_path):
    grammar = _grammar()
    second = replace(grammar.feature_transforms[0], output_id="return_10d", lookback_bars=10)
    grammar = replace(grammar, feature_transforms=(grammar.feature_transforms[0], second),
                      event_trigger=replace(grammar.event_trigger, feature_id="return_10d"))
    start = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    values = tuple(float(index) for index in range(12))
    first_history = FeatureSeries("return_5d", tuple(
        FeaturePoint(value, start + timedelta(minutes=index)) for index, value in enumerate(values)), "f" * 64)
    second_history = FeatureSeries("return_10d", tuple(
        FeaturePoint(value, start + timedelta(minutes=index)) for index, value in enumerate(values)), "e" * 64)
    redundant = analyze_strategy_redundancy(
        grammar, (first_history, second_history), decision_at=first_history.points[-1].available_at,
        correlation_threshold=0.95, minimum_observations=10,
    )
    assert redundant.has_invalid_redundancy
    ledger = BaselineTrialLedger(tmp_path / "redundant.sqlite",
                                 clock=lambda: start + timedelta(minutes=20))
    try:
        suite, _ = ledger.register_candidate(
            grammar, candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
            **_admission_kwargs(), **_manifest_kwargs(grammar, redundancy_report=redundant),
        )
        with pytest.raises(BaselineRegistrationError, match="invalid redundant momentum filters"):
            ledger.authorize_protected_backtest(suite.semantic_trial_sha256)
    finally:
        ledger.close()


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
    ledger.authorize_protected_backtest(suite.semantic_trial_sha256)
    permit = ledger.authorize_outcome_access(suite.semantic_trial_sha256)
    ledger.close()

    other = BaselineTrialLedger(tmp_path / "other.sqlite", clock=clock)
    try:
        with pytest.raises(BaselineRegistrationError, match="not present"):
            other.record_outcome_result(
                permit, result_sha256="d" * 64, outcome_disposition=OutcomeDisposition.FAILED,
            )
    finally:
        other.close()

    connection = sqlite3.connect(path)
    connection.execute("UPDATE baseline_trial_events SET payload_json=payload_json || ' '")
    connection.commit()
    connection.close()
    audit = BaselineTrialLedger(path, clock=clock)
    try:
        assert not audit.verify_chain()
        with pytest.raises(BaselineRegistrationError, match="hash chain is invalid"):
            audit.authorize_outcome_access(permit.semantic_trial_sha256)
    finally:
        audit.close()
