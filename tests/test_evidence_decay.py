from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.evidence_decay import (
    EvidenceDecayError,
    EvidenceDecayObservation,
    EvidenceDecayPlan,
    apply_evidence_decay_weights,
    calibrate_evidence_decay,
)
from financial_brain.learning.trajectory import TransitionEvidence


START = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)


def plan(**changes):
    values = {
        "plan_id": "evidence-decay-v1", "preregistration_sha256": "a" * 64,
        "predeclared_at": START - timedelta(days=10), "arm_id": "H003",
        "base_policy_sha256": "b" * 64,
        "candidate_half_lives_sessions": (1.0, 3.0, 10.0),
        "warmup_observations": 4, "selection_observations": 8,
        "validation_observations": 12, "block_length_sessions": 3,
        "bootstrap_replicates": 500, "trial_number": 1, "trial_budget": 5,
    }
    values.update(changes)
    return EvidenceDecayPlan(**values)


def observations(*, shifted=True):
    rows = []
    for index in range(40):
        decided = START + timedelta(days=index)
        value = 100.0 if shifted and index >= 8 else 10.0 if not shifted else 0.0
        rows.append(EvidenceDecayObservation(
            index + 1, f"session-{index + 1}", "H003", decided,
            decided + timedelta(hours=6), value, f"{index + 1:064x}",
            TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION, True,
        ))
    return tuple(rows)


def test_decay_requires_predeclared_calibration_and_holdout_improvement():
    rows = observations()
    calibration = calibrate_evidence_decay(rows, plan=plan())
    assert calibration.enabled is True
    assert calibration.selected_half_life_sessions in {1.0, 3.0, 10.0}
    assert calibration.adjusted_interval_upper < 0
    assert calibration.conclusion == "DECAY_ENABLED_AFTER_HOLDOUT"

    weights = apply_evidence_decay_weights(
        rows, calibration=calibration, plan=plan(), as_of_sequence=30,
    )
    assert weights.enabled is True
    # The as-of session's own reward has not matured yet and must not enter its weights.
    assert weights.weights_by_session_id["session-29"] == pytest.approx(1.0)
    assert weights.weights_by_session_id["session-1"] < weights.weights_by_session_id["session-20"]
    assert "session-31" not in weights.weights_by_session_id


def test_no_predictive_improvement_keeps_decay_disabled_and_equal_weights():
    rows = observations(shifted=False)
    calibration = calibrate_evidence_decay(rows, plan=plan())
    assert calibration.enabled is False
    assert calibration.conclusion == "NO_SELECTION_WINDOW_IMPROVEMENT"
    weights = apply_evidence_decay_weights(
        rows, calibration=calibration, plan=plan(), as_of_sequence=30,
    )
    assert weights.enabled is False
    assert weights.half_life_sessions is None
    assert set(weights.weights_by_session_id.values()) == {1.0}


def test_calibration_plan_cannot_be_changed_after_calibration_or_rehashed_by_caller():
    rows = observations()
    frozen_plan = plan()
    calibration = calibrate_evidence_decay(rows, plan=frozen_plan)
    changed_plan = plan(candidate_half_lives_sessions=(2.0, 3.0, 10.0))
    with pytest.raises(EvidenceDecayError, match="does not match"):
        apply_evidence_decay_weights(
            rows, calibration=calibration, plan=changed_plan, as_of_sequence=30,
        )
    forged = replace(calibration, selected_half_life_sessions=999.0)
    with pytest.raises(EvidenceDecayError, match="recomputed"):
        apply_evidence_decay_weights(
            rows, calibration=forged, plan=frozen_plan, as_of_sequence=30,
        )


def test_decay_cannot_be_applied_inside_calibration_window_or_with_future_data():
    rows = observations()
    frozen_plan = plan()
    calibration = calibrate_evidence_decay(rows, plan=frozen_plan)
    with pytest.raises(EvidenceDecayError, match="only after"):
        apply_evidence_decay_weights(
            rows, calibration=calibration, plan=frozen_plan, as_of_sequence=24,
        )
    no_asof = tuple(row for row in rows if row.sequence != 30)
    with pytest.raises(EvidenceDecayError, match="cannot silently omit"):
        apply_evidence_decay_weights(
            no_asof, calibration=calibration, plan=frozen_plan, as_of_sequence=30,
        )
