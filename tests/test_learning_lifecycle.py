from datetime import datetime, timedelta, timezone
import sqlite3
from threading import Barrier, Thread

import pytest

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.agents.outcomes import (
    OutcomeEvidenceTier,
    ResearchOutcome,
    ResearchOutcomeStatus,
)
from financial_brain.learning.lifecycle import (
    LearningLifecycle,
    LearningLifecycleError,
    TrialIdentity,
)

NOW = datetime(2026, 11, 27, 9, 15, tzinfo=timezone.utc)
H = "a" * 64


def identity(trial_id="trial-1"):
    return TrialIdentity(
        trial_id=trial_id,
        hypothesis_sha256=H,
        family="opening_range_breakout",
        universe=("NSE:INFY", "NSE:RELIANCE"),
        horizon="intraday_15m",
        dataset_version="kite-nse-minute-bars-2026-11-27-v1",
        dataset_sha256="b" * 64,
        feature_set=("atr_14", "returns_1m", "volume_zscore"),
        feature_schema_sha256="c" * 64,
        contract_bundle_sha256="1" * 64,
        action_space=("BUY", "NO_TRADE"),
        reward_definition_sha256="d" * 64,
        risk_coefficients_sha256="9" * 64,
        code_sha256="e" * 64,
        cost_model_sha256="f" * 64,
    )


def make_trial(ledger, trial_id="trial-1"):
    frozen = identity(trial_id)
    ledger.create_trial(frozen, event_id=f"{trial_id}:hypothesis", actor_id="research-agent",
                        actor_type="RESEARCH_AGENT", reason="registered testable market mechanism",
                        evidence_sha256=H, occurred_at=NOW)
    return frozen


def advance(ledger, trial_id, state, index, *, actor=None, approval=None, at=None):
    actors = {
        "REGISTERED": ("human-reviewer", "HUMAN_REVIEWER"),
        "TRAINED": ("experiment-runner", "EXPERIMENT_EXECUTOR"),
        "OOS_TESTED": ("evaluator", "EVALUATOR"),
        "SHADOW": ("paper-operator", "PAPER_OPERATOR"),
        "FORWARD_CANDIDATE": ("evaluator", "EVALUATOR"),
        "REVIEWED": ("human-reviewer", "HUMAN_REVIEWER"),
        "RETIRED": ("human-reviewer", "HUMAN_REVIEWER"),
    }
    actor_id, actor_type = actor or actors[state]
    return ledger.advance(trial_id, state=state, event_id=f"{trial_id}:{state.lower()}",
                          actor_id=actor_id, actor_type=actor_type, reason=f"evidence for {state}",
                          evidence_sha256=H, approval_sha256=approval,
                          occurred_at=at or NOW + timedelta(minutes=index))


def test_full_research_to_review_lifecycle_is_persisted_and_verified(tmp_path):
    path = tmp_path / "learning.sqlite"
    ledger = LearningLifecycle(path)
    frozen = make_trial(ledger)
    assert frozen.universe == ("NSE:INFY", "NSE:RELIANCE")
    states = ("REGISTERED", "TRAINED", "OOS_TESTED", "SHADOW", "FORWARD_CANDIDATE", "REVIEWED", "RETIRED")
    for index, state in enumerate(states, start=1):
        advance(ledger, "trial-1", state, index, approval=H if state == "REVIEWED" else None)
    assert ledger.status("trial-1") == "RETIRED"
    assert [event["state"] for event in ledger.events("trial-1")] == ["HYPOTHESIS", *states]
    assert ledger.verify()
    ledger.close()

    reopened = LearningLifecycle(path)
    assert reopened.status("trial-1") == "RETIRED"
    assert reopened.verify()
    reopened.close()


def test_state_machine_rejects_skips_and_unauthorized_actors(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    make_trial(ledger)
    with pytest.raises(LearningLifecycleError, match="transition HYPOTHESIS -> TRAINED"):
        advance(ledger, "trial-1", "TRAINED", 1)
    with pytest.raises(LearningLifecycleError, match="authorized lifecycle actor"):
        advance(ledger, "trial-1", "REGISTERED", 1, actor=("model", "EXPERIMENT_EXECUTOR"))
    assert ledger.status("trial-1") == "HYPOTHESIS"
    ledger.close()


def test_human_review_requires_receipt_and_is_the_only_approval_transition(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    make_trial(ledger)
    for index, state in enumerate(("REGISTERED", "TRAINED", "OOS_TESTED", "SHADOW", "FORWARD_CANDIDATE"), 1):
        advance(ledger, "trial-1", state, index)
    with pytest.raises(LearningLifecycleError, match="human approval receipt"):
        advance(ledger, "trial-1", "REVIEWED", 6)
    advance(ledger, "trial-1", "REVIEWED", 6, approval=H)
    with pytest.raises(LearningLifecycleError, match="only accepted on REVIEWED"):
        advance(ledger, "trial-1", "RETIRED", 7, approval=H)
    ledger.close()


def test_trial_identity_is_immutable_and_hypothesis_create_is_idempotent(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    frozen = identity()
    args = dict(event_id="trial-1:hypothesis", actor_id="research-agent", actor_type="RESEARCH_AGENT",
                reason="testable mechanism", evidence_sha256=H, occurred_at=NOW)
    assert ledger.create_trial(frozen, **args)
    assert not ledger.create_trial(frozen, **args)
    with pytest.raises(LearningLifecycleError, match="identity is immutable"):
        ledger.create_trial(identity().__class__(**{**identity().body(), "horizon": "swing_5d"}),
                            event_id="trial-1:hypothesis-v2", **{k:v for k,v in args.items() if k!="event_id"})
    with pytest.raises(LearningLifecycleError, match="identity is immutable"):
        ledger.create_trial(identity().__class__(**{**identity().body(), "feature_set": ("new_feature",)}),
                            event_id="trial-1:hypothesis-v3", **{k:v for k,v in args.items() if k!="event_id"})
    ledger.close()


def test_trial_identity_freezes_explicit_dataset_version_and_feature_set(tmp_path):
    frozen = identity()
    assert frozen.dataset_version == "kite-nse-minute-bars-2026-11-27-v1"
    assert frozen.feature_set == ("atr_14", "returns_1m", "volume_zscore")
    assert frozen.feature_set == tuple(sorted(frozen.feature_set))
    with pytest.raises(LearningLifecycleError, match="feature_set must be a nonempty unique tuple"):
        identity().__class__(**{**frozen.body(), "feature_set": ()})
    with pytest.raises(LearningLifecycleError, match="dataset_version is required"):
        identity().__class__(**{**frozen.body(), "dataset_version": " "})
    changed_risk = identity().__class__(**{**frozen.body(), "risk_coefficients_sha256": "8" * 64})
    assert changed_risk.sha256 != frozen.sha256
    with pytest.raises(LearningLifecycleError, match="risk_coefficients_sha256"):
        identity().__class__(**{**frozen.body(), "risk_coefficients_sha256": "bad"})


def test_event_idempotency_rejects_conflicting_replay_and_retirement_is_terminal(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    make_trial(ledger)
    first = dict(state="REGISTERED", event_id="trial-1:registered", actor_id="reviewer",
                 actor_type="HUMAN_REVIEWER", reason="reviewed registration", evidence_sha256=H,
                 occurred_at=NOW + timedelta(minutes=1))
    assert ledger.advance("trial-1", **first)
    assert not ledger.advance("trial-1", **first)
    with pytest.raises(LearningLifecycleError, match="event ID is immutable"):
        ledger.advance("trial-1", **(first | {"reason": "changed replay"}))
    advance(ledger, "trial-1", "RETIRED", 2)
    with pytest.raises(LearningLifecycleError, match="terminal"):
        ledger.advance("trial-1", state="REGISTERED", event_id="trial-1:after-retirement",
                       actor_id="reviewer", actor_type="HUMAN_REVIEWER", reason="invalid revival",
                       evidence_sha256=H, occurred_at=NOW + timedelta(minutes=3))
    assert ledger.verify()
    ledger.close()


def test_event_clocks_cannot_move_backward_and_naive_timestamps_fail(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    make_trial(ledger)
    with pytest.raises(LearningLifecycleError, match="backdated"):
        advance(ledger, "trial-1", "REGISTERED", 1, at=NOW - timedelta(seconds=1))
    with pytest.raises(LearningLifecycleError, match="timezone-aware"):
        ledger.advance("trial-1", state="REGISTERED", event_id="naive", actor_id="reviewer",
                       actor_type="HUMAN_REVIEWER", reason="bad time", evidence_sha256=H,
                       occurred_at=datetime(2026, 11, 27, 9, 15))
    ledger.close()


def test_event_and_trial_rows_are_append_only(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    make_trial(ledger)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        ledger._con.execute("UPDATE learning_trials SET identity_sha256=? WHERE trial_id=?", ["b" * 64, "trial-1"])
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ledger._con.execute("DELETE FROM learning_events WHERE event_id=?", ["trial-1:hypothesis"])
    assert ledger.verify()
    ledger.close()


def test_multiple_trials_share_one_global_hash_chain(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    make_trial(ledger, "trial-a")
    make_trial(ledger, "trial-b")
    advance(ledger, "trial-a", "REGISTERED", 1)
    assert [event["sequence"] for event in ledger.events()] == [1, 2, 3]
    assert ledger.verify()
    ledger.close()


def test_concurrent_advances_from_same_predecessor_cannot_both_commit(tmp_path):
    path = tmp_path / "learning.sqlite"
    setup = LearningLifecycle(path)
    make_trial(setup)
    setup.close()
    barrier = Barrier(2)
    outcomes = []

    def attempt(event_id):
        ledger = LearningLifecycle(path)
        barrier.wait()
        try:
            outcomes.append(ledger.advance(
                "trial-1", state="REGISTERED", event_id=event_id, actor_id="reviewer",
                actor_type="HUMAN_REVIEWER", reason="reviewed registration",
                evidence_sha256=H, occurred_at=NOW + timedelta(minutes=1)))
        except LearningLifecycleError as exc:
            outcomes.append(str(exc))
        finally:
            ledger.close()

    threads = [Thread(target=attempt, args=(f"concurrent-{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert all(not thread.is_alive() for thread in threads)
    assert outcomes.count(True) == 1
    assert sum(isinstance(value, str) and "transition REGISTERED -> REGISTERED" in value
               for value in outcomes) == 1
    ledger = LearningLifecycle(path)
    assert ledger.status("trial-1") == "REGISTERED"
    assert [event["state"] for event in ledger.events("trial-1")] == ["HYPOTHESIS", "REGISTERED"]
    assert ledger.verify()
    ledger.close()


def test_concurrent_identical_trial_creation_is_idempotent(tmp_path):
    path = tmp_path / "learning.sqlite"
    initialized = LearningLifecycle(path)
    initialized.close()
    barrier = Barrier(2)
    outcomes = []

    def create():
        ledger = LearningLifecycle(path)
        barrier.wait()
        try:
            outcomes.append(ledger.create_trial(
                identity(), event_id="trial-1:hypothesis", actor_id="research-agent",
                actor_type="RESEARCH_AGENT", reason="registered testable market mechanism",
                evidence_sha256=H, occurred_at=NOW))
        except Exception as exc:  # preserve concrete failure for an actionable assertion
            outcomes.append(exc)
        finally:
            ledger.close()

    threads = [Thread(target=create) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert all(not thread.is_alive() for thread in threads)
    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 1
    assert not any(isinstance(value, Exception) for value in outcomes)
    ledger = LearningLifecycle(path)
    assert ledger.status("trial-1") == "HYPOTHESIS"
    assert [event["state"] for event in ledger.events("trial-1")] == ["HYPOTHESIS"]
    assert ledger.verify()
    ledger.close()


def test_paper_confirmation_cannot_be_recorded_as_oos_evaluation(tmp_path):
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    make_trial(ledger)
    advance(ledger, "trial-1", "REGISTERED", 1)
    advance(ledger, "trial-1", "TRAINED", 2)
    outcome = ResearchOutcome(
        hypothesis_id="trial-1",
        status=ResearchOutcomeStatus.PAPER_CONFIRMED,
        evaluated_at_utc=NOW + timedelta(minutes=3),
        evidence_tier=OutcomeEvidenceTier.LOCAL_PAPER,
        evidence_refs=(EvidenceRef(
            evidence_id="paper-session-1", sha256="8" * 64,
            available_at_utc=NOW + timedelta(minutes=2), source_id="local-paper-book"),),
        reason_codes=("PROSPECTIVE_PAPER_THRESHOLD_MET",),
    )
    with pytest.raises(LearningLifecycleError, match="not an out-of-sample evaluation outcome"):
        ledger.advance_evaluation_outcome(
            outcome, event_id="paper-confirmed-at-oos", evaluator_id="evaluator")
    assert ledger.status("trial-1") == "TRAINED"
    assert ledger.verify()
    ledger.close()
