from datetime import date, datetime, timedelta, timezone
import hashlib
import json

import pytest

from financial_brain.learning.behavior_cloning import (
    BehaviorCloningError,
    fit_behavior_cloners,
)
from financial_brain.learning.trajectory import (
    EpisodeKey,
    PropensityStatus,
    Transition,
    TransitionEvidence, TransitionRewardEligibility,
    RewardHorizonSpec, RewardHorizonUnit, TrajectoryError,
)


START = datetime(2026, 10, 1, 9, 15, tzinfo=timezone.utc)


def transition(index, *, chosen=None, evidence=TransitionEvidence.LOCAL_PAPER):
    signal = -1.0 if index % 2 == 0 else 1.0
    action = chosen or ("SHORT" if signal < 0 else "LONG")
    decided = START + timedelta(minutes=index)
    return Transition(
        episode=EpisodeKey("bc-dataset-v1", "NSE:INFY", f"session-{index}", "bc-demo",
                           "logged-policy-v1", "paper-account", f"episode-{index}"),
        decision_id=f"decision-{index}", action_decision_ts=decided,
        state_available_at=decided, first_eligible_fill_ts=decided + timedelta(seconds=1),
        state={"signal": signal, "volatility": 0.2 + (index % 3) * 0.01},
        eligible_actions=("NO_TRADE", "LONG", "SHORT"), chosen_action=action,
        propensity_status=PropensityStatus.UNAVAILABLE, action_probability=None,
        outcome_status="RESOLVED", fill=None, reward=float(signal),
        next_state={"signal": signal * 0.9, "volatility": 0.2},
        next_state_available_at=decided + timedelta(seconds=10), done=True,
        evidence=evidence, provenance_sha256="a" * 64,
        source_event_sha256=f"{index + 1:064x}",
        reward_horizon=RewardHorizonSpec("one-session-close", RewardHorizonUnit.EXCHANGE_SESSION,
                                         1, 1, "SESSION_CLOSE"),
        reward_elapsed_units=1, reward_resolution_event="SESSION_CLOSE",
        reward_matured_at=decided + timedelta(seconds=10),
    )


def eligibility(row, *, eligible=True):
    coverage = 1.0
    quote_hash = "f" * 64
    report = {
        "decision_id": row.decision_id, "transition_sha256": row.row_sha256,
        "eligible": eligible, "blockers": [] if eligible else ["DATA_RIGHTS_MISSING"],
        "observed_quote_coverage": coverage, "quote_evidence_sha256": quote_hash,
    }
    payload = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    return TransitionRewardEligibility(
        row.decision_id, row.row_sha256, eligible,
        () if eligible else ("DATA_RIGHTS_MISSING",), coverage, quote_hash,
        payload, hashlib.sha256(payload).hexdigest(),
    )


def dataset(count=20):
    rows = tuple(transition(index) for index in range(count))
    receipts = tuple(eligibility(row) for row in rows)
    return rows, receipts


def test_linear_and_mlp_clone_logged_actions_only_within_feasible_inference_support():
    rows, receipts = dataset()
    models = fit_behavior_cloners(rows, reward_eligibility=receipts,
                                  dataset_as_of=date(2026, 10, 2))
    assert models.training_row_count == 20
    assert models.training_episode_count == 20
    assert models.training_actions == ("LONG", "SHORT")
    assert len(models.training_manifest_sha256) == 64
    for model in ("linear", "mlp"):
        result = models.predict({"signal": 1.0, "volatility": 0.22},
                                eligible_actions=("NO_TRADE", "LONG"), model=model)
        assert result.action == "LONG"
        assert set(result.probabilities) == {"LONG"}
        assert sum(result.probabilities.values()) == pytest.approx(1.0)
        assert "SHORT" not in result.probabilities


def test_rights_receipt_maturity_and_hash_binding_are_required():
    rows, receipts = dataset()
    denied = (eligibility(rows[0], eligible=False), *receipts[1:])
    with pytest.raises(BehaviorCloningError, match="eligible rights/quote"):
        fit_behavior_cloners(rows, reward_eligibility=denied, dataset_as_of=date(2026, 10, 2))
    forged = (eligibility(transition(100)), *receipts[1:])
    with pytest.raises(BehaviorCloningError, match="exactly one eligibility"):
        fit_behavior_cloners(rows, reward_eligibility=forged, dataset_as_of=date(2026, 10, 2))
    with pytest.raises(BehaviorCloningError, match="maturity"):
        fit_behavior_cloners(rows, reward_eligibility=receipts, dataset_as_of=date(2026, 9, 30))


def test_fixture_actions_and_inconsistent_training_support_are_refused():
    rows, receipts = dataset()
    synthetic_row = transition(20, evidence=TransitionEvidence.SYNTHETIC_STRESS)
    synthetic_rows = (*rows[:-1], synthetic_row)
    synthetic_receipts = (*receipts[:-1], eligibility(synthetic_row))
    with pytest.raises(BehaviorCloningError, match="synthetic"):
        fit_behavior_cloners(synthetic_rows, reward_eligibility=synthetic_receipts,
                             dataset_as_of=date(2026, 10, 2))
    with pytest.raises(TrajectoryError, match="outside behavior-policy support"):
        transition(6, chosen="BUY")


def test_inference_falls_back_to_no_trade_or_abstains_for_unseen_actions():
    rows, receipts = dataset()
    models = fit_behavior_cloners(rows, reward_eligibility=receipts,
                                  dataset_as_of=date(2026, 10, 2))
    fallback = models.predict({"signal": 1.0, "volatility": 0.22},
                              eligible_actions=("NO_TRADE",), model="linear")
    assert fallback.action == "NO_TRADE"
    assert fallback.abstained is True
    abstain = models.predict({"signal": 1.0, "volatility": 0.22},
                             eligible_actions=("BUY",), model="mlp")
    assert abstain.action == "ABSTAIN"
    assert abstain.abstained is True

