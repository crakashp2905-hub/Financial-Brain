import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_baselines import (
    BaselineKind,
    BaselineRegistrationError,
    BaselineTrialLedger,
    build_baseline_suite,
)
from test_strategy_grammar import _grammar


def test_every_semantic_candidate_gets_the_same_complete_predeclared_null_suite():
    grammar = _grammar()
    equivalent_label = replace(grammar, strategy_id="other-name", version="42")

    suite = build_baseline_suite(grammar, cost_schedule_bundle_sha256="d" * 64)
    repeated = build_baseline_suite(equivalent_label, cost_schedule_bundle_sha256="d" * 64)

    assert {row.kind for row in suite.baselines} == set(BaselineKind)
    assert suite.sha256() == repeated.sha256()
    random_null = next(row for row in suite.baselines if row.kind is BaselineKind.MATCHED_RANDOM_TIMING)
    assert random_null.random_seed == int(suite.semantic_trial_sha256[:16], 16)
    assert all(row.horizon_bars == grammar.forecast_horizon_bars for row in suite.baselines)
    assert all("venues" in dict(row.matching_contract) for row in suite.baselines)


def test_append_only_ledger_requires_registration_before_authorized_result(tmp_path):
    times = iter((datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC)))
    ledger = BaselineTrialLedger(tmp_path / "baseline.sqlite", clock=lambda: next(times))
    try:
        suite, registration_hash = ledger.register_candidate(
            _grammar(), candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
        )
        permit = ledger.authorize_outcome_access(suite.semantic_trial_sha256)
        result_event = ledger.record_outcome_result(permit, result_sha256="d" * 64)

        assert len(registration_hash) == len(result_event) == 64
        assert permit.registration_event_hash == registration_hash
        assert permit.authorized_at > datetime(2026, 1, 1, tzinfo=UTC)
        assert ledger.verify_chain()
        with pytest.raises(BaselineRegistrationError, match="already registered"):
            ledger.register_candidate(
                _grammar(), candidate_code_sha256="c" * 64, cost_schedule_bundle_sha256="d" * 64,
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
        )
        with pytest.raises(BaselineRegistrationError, match="strictly after"):
            same_time_ledger.authorize_outcome_access(suite.semantic_trial_sha256)
    finally:
        same_time_ledger.close()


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
