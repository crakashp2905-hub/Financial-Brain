from datetime import date, datetime, timedelta, timezone
import hashlib
import json

import pytest

from financial_brain.learning.action_support import (
    ActionSupportError,
    fit_state_action_support,
)
from financial_brain.learning.trajectory import (
    EpisodeKey,
    PropensityStatus,
    RewardHorizonSpec,
    RewardHorizonUnit,
    Transition,
    TransitionEvidence,
    TransitionRewardEligibility,
)


START = datetime(2026, 10, 1, 9, 15, tzinfo=timezone.utc)


def row(index, *, action=None, volatility=None, evidence=TransitionEvidence.LOCAL_PAPER):
    signal = -1.0 if index % 2 == 0 else 1.0
    chosen = action or ("SHORT" if signal < 0 else "LONG")
    decided = START + timedelta(minutes=index)
    return Transition(
        episode=EpisodeKey("support-v1", "NSE:INFY", f"session-{index}", "support-test",
                           "logged-v1", "paper", f"episode-{index}"),
        decision_id=f"d-{index}", action_decision_ts=decided, state_available_at=decided,
        first_eligible_fill_ts=decided + timedelta(seconds=1),
        state={"signal": signal, "volatility": 0.2 + (index % 3) * 0.01
               if volatility is None else volatility},
        eligible_actions=("NO_TRADE", "LONG", "SHORT", "CASH"), chosen_action=chosen,
        propensity_status=PropensityStatus.UNAVAILABLE, action_probability=None,
        outcome_status="RESOLVED", fill=None, reward=signal,
        next_state={"signal": signal * 0.9, "volatility": 0.2},
        next_state_available_at=decided + timedelta(seconds=10), done=True,
        evidence=evidence, provenance_sha256="a" * 64,
        source_event_sha256=f"{index + 1:064x}",
        reward_horizon=RewardHorizonSpec("session-close", RewardHorizonUnit.EXCHANGE_SESSION,
                                         1, 1, "SESSION_CLOSE"),
        reward_elapsed_units=1, reward_resolution_event="SESSION_CLOSE",
        reward_matured_at=decided + timedelta(seconds=10),
    )


def receipt(transition):
    body = {"decision_id": transition.decision_id, "transition_sha256": transition.row_sha256,
            "eligible": True, "blockers": [], "observed_quote_coverage": 1.0,
            "quote_evidence_sha256": "f" * 64}
    payload = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return TransitionRewardEligibility(
        transition.decision_id, transition.row_sha256, True, (), 1.0, "f" * 64,
        payload, hashlib.sha256(payload).hexdigest(),
    )


def train(rows=None, **kwargs):
    data = tuple(rows or (row(index) for index in range(20)))
    return fit_state_action_support(
        data, reward_eligibility=tuple(receipt(item) for item in data),
        dataset_as_of=date(2026, 10, 2), **kwargs,
    )


def test_support_reports_action_occupancy_and_state_action_neighborhood():
    model = train()
    long = model.assess({"signal": 1.0, "volatility": 0.21}, "LONG",
                        eligible_actions=("LONG", "SHORT"))
    short = model.assess({"signal": -1.0, "volatility": 0.21}, "SHORT",
                         eligible_actions=("LONG", "SHORT"))
    assert long.in_distribution is True
    assert long.reason == "WITHIN_CALIBRATED_LOGGED_SUPPORT"
    assert long.observed_action_count == 10
    assert long.action_occupancy_fraction == pytest.approx(0.5)
    assert short.in_distribution is True
    assert long.receipt_sha256 == model.assess(
        {"signal": 1.0, "volatility": 0.21}, "LONG",
        eligible_actions=("LONG", "SHORT"),
    ).receipt_sha256


def test_unseen_action_extreme_state_and_infeasible_query_fail_safe():
    model = train()
    unseen = model.assess({"signal": 0.0, "volatility": 0.21}, "CASH",
                          eligible_actions=("CASH", "LONG"))
    assert unseen.in_distribution is False
    assert unseen.reason == "ACTION_NEVER_OBSERVED"
    extreme = model.assess({"signal": 50.0, "volatility": 10.0}, "LONG",
                           eligible_actions=("LONG",))
    assert extreme.in_distribution is False
    assert extreme.reason == "STATE_ACTION_OUT_OF_DISTRIBUTION"
    with pytest.raises(ActionSupportError, match="feasible support"):
        model.assess({"signal": 1.0, "volatility": 0.21}, "LONG",
                     eligible_actions=("SHORT",))


def test_insufficient_actions_and_non_mature_or_fixture_data_are_not_calibrated():
    rows = tuple(row(index, action="LONG" if index < 18 else "SHORT") for index in range(20))
    model = train(rows, minimum_action_samples=5)
    rare = model.assess({"signal": 1.0, "volatility": 0.21}, "SHORT",
                        eligible_actions=("LONG", "SHORT"))
    assert rare.in_distribution is False
    assert rare.reason == "INSUFFICIENT_ACTION_SUPPORT"
    fixture_rows = tuple(row(index, evidence=TransitionEvidence.DETERMINISTIC_FIXTURE)
                         for index in range(20))
    with pytest.raises(ActionSupportError, match="fixture"):
        train(fixture_rows)


def test_support_calibration_parameters_and_feature_schema_are_frozen():
    with pytest.raises(ActionSupportError, match="parameters"):
        train(k_neighbors=4, minimum_action_samples=5)
    model = train()
    with pytest.raises(ActionSupportError, match="feature schema"):
        model.assess({"signal": 1.0}, "LONG", eligible_actions=("LONG",))

