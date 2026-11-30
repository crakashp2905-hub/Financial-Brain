from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json

import pytest

from financial_brain.forward_edge.data_permissions import DataPermission, DataUse, PermissionStatus
from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.forward_edge.quote_archive import QuoteArchive
from financial_brain.learning.trajectory import (
    EpisodeKey,
    PropensityStatus,
    RewardHorizonSpec,
    RewardHorizonUnit,
    TrajectoryError,
    Transition,
    TransitionEvidence,
    build_trajectory_snapshot,
    evaluate_transition_reward_eligibility,
    read_trajectory_parquet_snapshot,
    verify_trajectory_parquet_snapshot,
    write_trajectory_parquet_snapshot,
    write_trajectory_snapshot,
)

T0 = datetime(2026, 11, 24, 9, 15, tzinfo=timezone.utc)
H = "a" * 64


def episode() -> EpisodeKey:
    return EpisodeKey("dataset-v1", "NSE:INFY", "session-1", "momentum", "policy-v1", "paper-1", "ep-1")


def row(**changes) -> Transition:
    body = {
        "episode": episode(), "decision_id": "decision-1",
        "action_decision_ts": T0, "state_available_at": T0,
        "first_eligible_fill_ts": T0 + timedelta(seconds=1),
        "state": {"mid": 100.0, "nested": {"vol": 0.2}},
        "eligible_actions": ("NO_TRADE", "LONG"), "chosen_action": "LONG",
        "propensity_status": PropensityStatus.UNAVAILABLE, "action_probability": None,
        "outcome_status": "PENDING", "fill": None, "reward": None, "next_state": None,
        "next_state_available_at": None,
        "done": False, "evidence": TransitionEvidence.LOCAL_PAPER,
        "provenance_sha256": H, "source_event_sha256": "b" * 64,
    }
    return Transition(**(body | changes))


def test_transition_hash_is_stable_and_nested_state_is_immutable():
    source_state = {"mid": 100.0, "nested": {"vol": 0.2}}
    first = row(state=source_state)
    source_state["mid"] = 999.0
    assert first.state["mid"] == 100.0
    with pytest.raises(TypeError):
        first.state["mid"] = 101.0
    with pytest.raises(TypeError):
        first.state["nested"]["vol"] = 0.4
    assert first.row_sha256 == row().row_sha256


def test_missing_propensity_is_explicit_and_never_fabricated():
    with pytest.raises(TrajectoryError, match="fabricated probability"):
        row(action_probability=0.5)
    assert row().propensity_status is PropensityStatus.UNAVAILABLE


def test_known_propensity_requires_probability_in_unit_interval():
    assert row(propensity_status=PropensityStatus.KNOWN, action_probability=0.25).action_probability == 0.25
    with pytest.raises(TrajectoryError, match=r"in \(0, 1\]"):
        row(propensity_status=PropensityStatus.KNOWN, action_probability=0)


def test_transition_rejects_fill_before_decision_and_unsupported_action():
    with pytest.raises(TrajectoryError, match="must follow"):
        row(first_eligible_fill_ts=T0 - timedelta(seconds=1))
    with pytest.raises(TrajectoryError, match="must follow"):
        row(first_eligible_fill_ts=T0)
    with pytest.raises(TrajectoryError, match="state cannot be available after"):
        row(state_available_at=T0 + timedelta(milliseconds=1))
    with pytest.raises(TrajectoryError, match="outside behavior-policy support"):
        row(chosen_action="SHORT")


def test_replay_and_fixtures_cannot_be_claimed_as_observed_fills():
    for evidence in (TransitionEvidence.HISTORICAL_REPLAY, TransitionEvidence.DETERMINISTIC_FIXTURE,
                     TransitionEvidence.SYNTHETIC_STRESS):
        with pytest.raises(TrajectoryError, match="cannot be labeled observed"):
            row(evidence=evidence, outcome_status="OBSERVED_FILL", fill={"quantity": 1})


def test_no_trade_and_rejected_opportunities_are_representable_with_reasons():
    no_trade = row(chosen_action="NO_TRADE", outcome_status="NO_TRADE", rejected_reason_codes=("STALE_QUOTE",),
                   reward=0.0, next_state={"mid": 100.0},
                   next_state_available_at=T0 + timedelta(seconds=1), done=False)
    assert no_trade.chosen_action == "NO_TRADE"
    with pytest.raises(TrajectoryError, match="reason codes"):
        row(outcome_status="REJECTED", rejected_reason_codes=())


def test_row_hash_mismatch_is_rejected():
    value = row()
    with pytest.raises(TrajectoryError, match="does not match"):
        replace(value, row_sha256="c" * 64)


def _resolved_pair():
    first = row(
        outcome_status="RESOLVED",
        reward=1.0,
        next_state={"mid": 101.0, "nested": {"vol": 0.2}},
        next_state_available_at=T0 + timedelta(seconds=1),
    )
    second = row(
        decision_id="decision-2",
        action_decision_ts=T0 + timedelta(seconds=2),
        state_available_at=T0 + timedelta(seconds=1),
        first_eligible_fill_ts=T0 + timedelta(seconds=3),
        outcome_status="RESOLVED",
        state={"mid": 101.0, "nested": {"vol": 0.2}},
        reward=2.0,
        next_state={"mid": 103.0},
        next_state_available_at=T0 + timedelta(seconds=3),
        done=True,
    )
    return first, second


def _quote_history(path, *, fraction=1.0, instrument_id="NSE:INFY", window_end_offset=11):
    expected = 10
    observed = int(fraction * expected)
    archive = QuoteArchive(path)
    try:
        for seq in range(1, observed + 1):
            received = T0 + timedelta(seconds=seq)
            archive.append(MarketEvent(
                f"quote-{seq}", EventKind.QUOTE, "NSE", instrument_id,
                received - timedelta(milliseconds=10), received, received,
                {"bid": 100 + seq, "ask": 101 + seq}, "kite-fixture", sequence=seq,
                evidence_id="fixture:trajectory-coverage",
            ))
        return archive.quote_history_coverage(
            venue="NSE", instrument_id=instrument_id, start=T0,
            end=T0 + timedelta(seconds=window_end_offset),
            as_of=T0 + timedelta(seconds=window_end_offset),
            expected_quote_observations=expected,
        )
    finally:
        archive.close()


def _reward_gate(transition, tmp_path, **changes):
    source = "kite-fixture"
    permissions = (
        DataPermission(source, DataUse.RESEARCH, PermissionStatus.USE_ALLOWED,
                       date(2026, 11, 24), None, "research-approval", "reviewer"),
        DataPermission(source, DataUse.RETENTION, PermissionStatus.USE_ALLOWED,
                       date(2026, 11, 24), None, "retention-approval", "reviewer"),
    )
    values = {
        "unresolved_fill_count": 0,
        "quote_history": _quote_history(tmp_path / f"quotes-{transition.decision_id}.sqlite"),
        "minimum_quote_coverage": 0.95,
        "required_sources": (source,),
        "permissions": permissions,
        "observed_on": date(2026, 11, 24),
        "retention_checked_on": date(2026, 11, 24),
    }
    return evaluate_transition_reward_eligibility(transition, **(values | changes))


def test_snapshot_bytes_are_independent_of_input_order_and_persist_exactly(tmp_path):
    first, second = _resolved_pair()

    eligibility = (_reward_gate(first, tmp_path), _reward_gate(second, tmp_path))
    forward = build_trajectory_snapshot((first, second), reward_eligibility=eligibility)
    reversed_input = build_trajectory_snapshot((second, first), reward_eligibility=eligibility)

    assert forward.payload == reversed_input.payload
    assert forward.sha256 == reversed_input.sha256
    assert forward.training_ready is True
    assert forward.transition_count == 2
    assert forward.episode_count == 1
    assert forward.eligible_transition_count == 2
    assert forward.excluded_episode_count == 0
    assert json.loads(forward.payload)["transitions"][0]["decision_id"] == "decision-1"
    assert write_trajectory_snapshot(forward, tmp_path / "nested" / "snapshot.json") == forward.sha256
    assert (tmp_path / "nested" / "snapshot.json").read_bytes() == forward.payload


def test_snapshot_keeps_pending_rows_but_blocks_training_use(tmp_path):
    pending = row()
    snapshot = build_trajectory_snapshot((pending,), reward_eligibility=(_reward_gate(pending, tmp_path),))

    assert snapshot.training_ready is False
    assert "UNRESOLVED_REWARD:ep-1:decision-1" in snapshot.blockers
    assert "decision-1:EXECUTION_OUTCOME_UNRESOLVED" in snapshot.blockers
    assert snapshot.eligible_transition_count == 0
    assert snapshot.excluded_episode_count == 1


def test_snapshot_without_reward_eligibility_is_not_training_ready():
    first, second = _resolved_pair()

    snapshot = build_trajectory_snapshot((first, second))

    assert snapshot.training_ready is False
    assert "REWARD_ELIGIBILITY_UNVERIFIED:decision-1" in snapshot.blockers
    assert "REWARD_ELIGIBILITY_UNVERIFIED:decision-2" in snapshot.blockers


def test_snapshot_excludes_bad_episode_but_keeps_valid_episode_trainable(tmp_path):
    valid, _ = _resolved_pair()
    invalid = row(
        episode=replace(episode(), episode_id="ep-2"),
        decision_id="decision-pending",
    )
    snapshot = build_trajectory_snapshot(
        (valid, invalid),
        reward_eligibility=(_reward_gate(valid, tmp_path), _reward_gate(invalid, tmp_path)),
    )

    document = json.loads(snapshot.payload)
    assert snapshot.training_ready is True
    assert snapshot.eligible_transition_count == 1
    assert snapshot.excluded_episode_count == 1
    assert len(document["training_episodes"]) == 1
    assert document["training_episodes"][0]["episode"]["episode_id"] == "ep-1"
    assert document["excluded_episodes"][0]["episode"]["episode_id"] == "ep-2"


def test_parquet_snapshot_is_schema_manifest_bound_and_offline_verifiable(tmp_path):
    first, second = _resolved_pair()
    snapshot = build_trajectory_snapshot(
        (first, second),
        reward_eligibility=(_reward_gate(first, tmp_path), _reward_gate(second, tmp_path)),
    )

    written = write_trajectory_parquet_snapshot(snapshot, tmp_path / "training.parquet")
    copied = write_trajectory_parquet_snapshot(snapshot, tmp_path / "training-copy.parquet")
    verified = verify_trajectory_parquet_snapshot(written.parquet_path)

    assert written.row_count == verified.row_count == 2
    assert written.parquet_sha256 == copied.parquet_sha256
    assert written.schema_sha256 == verified.schema_sha256
    assert verified.manifest_sha256 == written.manifest_sha256
    manifest = json.loads((tmp_path / "training.parquet.manifest.json").read_text())
    assert manifest["network_independent"] is True
    assert len(manifest["reward_eligibility"]) == 2
    assert manifest["reward_eligibility"][0]["report"]["permissions"]
    local_rows = read_trajectory_parquet_snapshot(written.parquet_path)
    assert len(local_rows) == 2
    assert local_rows[0]["decision_id"] == "decision-1"

    with open(written.parquet_path, "ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(TrajectoryError, match="bytes do not match"):
        verify_trajectory_parquet_snapshot(written.parquet_path)


def test_parquet_export_refuses_snapshot_with_no_eligible_episode(tmp_path):
    pending = row()
    snapshot = build_trajectory_snapshot(
        (pending,), reward_eligibility=(_reward_gate(pending, tmp_path),))

    with pytest.raises(TrajectoryError, match="at least one eligible"):
        write_trajectory_parquet_snapshot(snapshot, tmp_path / "blocked.parquet")


def test_reward_gate_blocks_unresolved_fill_thin_quotes_and_missing_rights(tmp_path):
    transition = _resolved_pair()[0]

    blocked = _reward_gate(
        transition, tmp_path, unresolved_fill_count=1,
        quote_history=_quote_history(tmp_path / "thin-quotes.sqlite", fraction=0.5), permissions=(),
    )

    assert blocked.eligible is False
    assert "UNRESOLVED_FILLS_PRESENT" in blocked.blockers
    assert "INSUFFICIENT_QUOTE_HISTORY" in blocked.blockers
    assert "DATA_RIGHTS_MISSING:kite-fixture:RESEARCH" in blocked.blockers
    assert "DATA_RIGHTS_MISSING:kite-fixture:RETENTION" in blocked.blockers


def test_reward_gate_rejects_permission_for_wrong_source_or_purpose(tmp_path):
    transition = _resolved_pair()[0]
    wrong = DataPermission(
        "other-source", DataUse.PAPER_SIMULATION, PermissionStatus.USE_ALLOWED,
        date(2026, 11, 24), None, "paper-only", "reviewer",
    )

    result = _reward_gate(transition, tmp_path, permissions=(wrong,))

    assert result.eligible is False
    assert set(result.blockers) == {
        "DATA_RIGHTS_MISSING:kite-fixture:RESEARCH",
        "DATA_RIGHTS_MISSING:kite-fixture:RETENTION",
    }


def test_reward_evidence_typed_summary_cannot_be_detached_from_report(tmp_path):
    result = _reward_gate(_resolved_pair()[0], tmp_path)

    with pytest.raises(TrajectoryError, match="typed summary are inconsistent"):
        replace(result, quote_coverage_fraction=0.5)


def test_reward_gate_rejects_quote_coverage_for_wrong_instrument_or_incomplete_window(tmp_path):
    transition = _resolved_pair()[0]
    wrong_instrument = _quote_history(
        tmp_path / "wrong-instrument.sqlite", instrument_id="NSE:OTHER")
    too_short_window = _quote_history(
        tmp_path / "short-window.sqlite", window_end_offset=0.5)

    wrong_symbol = _reward_gate(transition, tmp_path, quote_history=wrong_instrument)
    short = _reward_gate(transition, tmp_path, quote_history=too_short_window)

    assert "QUOTE_HISTORY_INSTRUMENT_MISMATCH" in wrong_symbol.blockers
    assert "QUOTE_HISTORY_WINDOW_INCOMPLETE" in short.blockers


def test_snapshot_rejects_broken_state_link_and_rows_after_terminal():
    first, second = _resolved_pair()
    broken_link = replace(second, state={"mid": -1.0}, row_sha256="")
    with pytest.raises(TrajectoryError, match="link previous next_state"):
        build_trajectory_snapshot((first, broken_link))

    nonterminal = replace(first, done=True, row_sha256="")
    with pytest.raises(TrajectoryError, match="terminal transition"):
        build_trajectory_snapshot((nonterminal, second))


def test_snapshot_rejects_duplicate_decisions_within_episode():
    first, _ = _resolved_pair()
    duplicate = replace(first, action_decision_ts=T0 + timedelta(milliseconds=500), row_sha256="")

    with pytest.raises(TrajectoryError, match="unique within a dataset snapshot"):
        build_trajectory_snapshot((first, duplicate))


def test_monthly_reward_cannot_mature_on_an_intraday_bar():
    monthly = RewardHorizonSpec(
        "monthly-book-v1", RewardHorizonUnit.EXCHANGE_SESSION, 15,
        14 * 24 * 60 * 60, "MONTHLY_REBALANCE_CLOSE",
    )
    with pytest.raises(TrajectoryError, match="below its frozen horizon units"):
        row(
            outcome_status="RESOLVED", reward=1.0, next_state={"mid": 101.0},
            next_state_available_at=T0 + timedelta(minutes=15), reward_horizon=monthly,
            reward_elapsed_units=1, reward_resolution_event="INTRADAY_BAR_CLOSE",
            reward_matured_at=T0 + timedelta(minutes=15),
        )


def test_monthly_reward_requires_period_resolution_and_snapshot_horizon_gate():
    monthly = RewardHorizonSpec(
        "monthly-book-v1", RewardHorizonUnit.EXCHANGE_SESSION, 15,
        14 * 24 * 60 * 60, "MONTHLY_REBALANCE_CLOSE",
    )
    matured = T0 + timedelta(days=20)
    resolved = row(
        outcome_status="RESOLVED", reward=1.0, next_state={"mid": 101.0},
        next_state_available_at=matured, reward_horizon=monthly,
        reward_elapsed_units=16, reward_resolution_event="MONTHLY_REBALANCE_CLOSE",
        reward_matured_at=matured,
    )
    assert resolved.reward_horizon == monthly
    with pytest.raises(TrajectoryError, match="resolution event differs"):
        row(
            outcome_status="RESOLVED", reward=1.0, next_state={"mid": 101.0},
            next_state_available_at=matured, reward_horizon=monthly,
            reward_elapsed_units=16, reward_resolution_event="BAR_CLOSE",
            reward_matured_at=matured,
        )
    missing = _resolved_pair()[0]
    snapshot = build_trajectory_snapshot((missing,), require_reward_horizon=True)
    assert any("REWARD_HORIZON_MISSING" in blocker for blocker in snapshot.blockers)
