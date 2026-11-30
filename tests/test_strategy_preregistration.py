from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_baselines import BaselineRegistrationError, BaselineTrialLedger
from financial_brain.research.strategy_interpreter import FeaturePoint
from financial_brain.research.strategy_preregistration import (
    StrategyPreregistrationError,
    evaluate_protected_strategy,
)
from test_strategy_baselines import _admission_kwargs, _manifest_kwargs
from test_strategy_grammar import _grammar


def _register(tmp_path):
    grammar = _grammar()
    clock_values = iter((datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC)))
    ledger = BaselineTrialLedger(tmp_path / "protected.db", clock=lambda: next(clock_values))
    suite, _ = ledger.register_candidate(
        grammar, candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
        **_admission_kwargs(), **_manifest_kwargs(grammar),
    )
    permit = ledger.authorize_protected_backtest(suite.semantic_trial_sha256)
    return grammar, ledger, permit


def _input():
    start = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    points = tuple(FeaturePoint(100 + index, start + timedelta(minutes=index)) for index in range(6))
    return {"close": points}, points[-1].available_at


def test_protected_evaluation_requires_exact_registered_dsl_data_protocol_and_window(tmp_path):
    grammar, ledger, permit = _register(tmp_path)
    inputs, decision_at = _input()
    try:
        result = evaluate_protected_strategy(
            ledger, permit, grammar, inputs, decision_at,
            dataset_manifest_sha256="a" * 64, evaluation_protocol_sha256="f" * 64,
        )
        assert result.grammar_sha256 == grammar.sha256()
        assert result.entry_triggered

        with pytest.raises(BaselineRegistrationError, match="data or protocol differs"):
            evaluate_protected_strategy(
                ledger, permit, grammar, inputs, decision_at,
                dataset_manifest_sha256="9" * 64, evaluation_protocol_sha256="f" * 64,
            )
        changed = replace(grammar, version="different")
        with pytest.raises(BaselineRegistrationError, match="data or protocol differs"):
            evaluate_protected_strategy(
                ledger, permit, changed, inputs, decision_at,
                dataset_manifest_sha256="a" * 64, evaluation_protocol_sha256="f" * 64,
            )
        with pytest.raises(BaselineRegistrationError, match="outside the preregistered evaluation window"):
            evaluate_protected_strategy(
                ledger, permit, grammar, inputs, datetime(2027, 1, 2, tzinfo=UTC),
                dataset_manifest_sha256="a" * 64, evaluation_protocol_sha256="f" * 64,
            )
    finally:
        ledger.close()


def test_outcome_permit_cannot_be_issued_before_protected_backtest_authorization(tmp_path):
    grammar = _grammar()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    ledger = BaselineTrialLedger(tmp_path / "gate.db", clock=lambda: now + timedelta(seconds=2))
    suite, _ = ledger.register_candidate(
        grammar, candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
        **_admission_kwargs(), **_manifest_kwargs(grammar),
    )
    try:
        with pytest.raises(BaselineRegistrationError, match="authorized before backtesting"):
            ledger.authorize_outcome_access(suite.semantic_trial_sha256)
    finally:
        ledger.close()


def test_backtest_authorization_is_one_time_and_validated_against_hash_chain(tmp_path):
    grammar, ledger, permit = _register(tmp_path)
    try:
        with pytest.raises(BaselineRegistrationError, match="already been authorized"):
            ledger.authorize_protected_backtest(permit.semantic_trial_sha256)
        inputs, decision_at = _input()
        altered_permit = replace(permit, authorization_event_sha256="0" * 64)
        with pytest.raises(BaselineRegistrationError, match="not present in this ledger"):
            evaluate_protected_strategy(
                ledger, altered_permit, grammar, inputs, decision_at,
                dataset_manifest_sha256="a" * 64, evaluation_protocol_sha256="f" * 64,
            )
    finally:
        ledger.close()


def test_protected_evaluation_rejects_missing_machine_permit():
    class DenyLedger:
        def verify_protected_backtest_permit(self, *args, **kwargs):
            return False

    inputs, decision_at = _input()
    with pytest.raises(StrategyPreregistrationError, match="not covered by a valid preregistration"):
        evaluate_protected_strategy(
            DenyLedger(), None, _grammar(), inputs, decision_at,  # type: ignore[arg-type]
            dataset_manifest_sha256="a" * 64, evaluation_protocol_sha256="f" * 64,
        )
