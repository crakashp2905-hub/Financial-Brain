from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.champion_governance import (
    ChampionGovernanceError,
    ChampionGovernanceStore,
    ChampionPolicy,
)
from financial_brain.forward_edge.economic_degradation import (
    EconomicDegradationError,
    EconomicDegradationPolicy,
    SessionNetExcess,
    apply_economic_degradation_rollback,
    evaluate_economic_degradation,
)


NOW = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
SUCCESS_RECEIPT = "a" * 64
MODEL_SHA = "b" * 64


def _rows(values: list[float]) -> list[SessionNetExcess]:
    start = NOW.date() - timedelta(days=len(values))
    return [
        SessionNetExcess(f"session-{i}", (start + timedelta(days=i)).isoformat(), value)
        for i, value in enumerate(values)
    ]


def _evaluate(values: list[float], *, receipt: str | None = SUCCESS_RECEIPT):
    return evaluate_economic_degradation(
        strategy_id="momentum-v2",
        model_sha256=MODEL_SHA,
        initial_success_receipt_sha256=receipt,
        observations=_rows(values),
        policy=EconomicDegradationPolicy(
            min_sessions=5, hac_lags=0, confidence_z=1.96,
        ),
    )


def test_monitor_is_inactive_without_prior_success_and_restricts_small_forward_samples():
    inactive = _evaluate([1.0] * 5, receipt=None)
    assert inactive.status == "NOT_ACTIVE"
    assert inactive.action == "NO_CHANGE"

    small = _evaluate([1.0, 1.0])
    assert small.status == "INSUFFICIENT_EVIDENCE"
    assert small.action == "RESTRICT_ALLOCATION"
    assert small.observations_count == 2


def test_hac_monitor_retains_clearly_positive_edge_and_restricts_uncertain_edge():
    healthy = _evaluate([2.0] * 8)
    assert healthy.status == "HEALTHY"
    assert healthy.action == "RETAIN"
    assert healthy.lower_bound_bps == 2.0
    assert len(healthy.report_sha256) == 64

    inconclusive = _evaluate([-1.0, 1.0, -1.0, 1.0, -1.0, 1.0])
    assert inconclusive.status == "INCONCLUSIVE"
    assert inconclusive.action == "RESTRICT_ALLOCATION"


def test_confident_nonpositive_forward_value_recommends_deallocation():
    degraded = _evaluate([-2.0] * 8)
    assert degraded.status == "DEGRADED"
    assert degraded.action == "DEALLOCATE"
    assert degraded.upper_bound_bps == -2.0


@pytest.mark.parametrize("observations", [
    [SessionNetExcess("same", "2026-11-01", 1.0), SessionNetExcess("same", "2026-11-02", 1.0)],
    [SessionNetExcess("one", "2026-11-01", 1.0), SessionNetExcess("two", "2026-11-01", 1.0)],
    [SessionNetExcess("one", "2026-11-01", float("nan"))],
    [SessionNetExcess("one", "2026-11-1", 1.0)],
])
def test_monitor_rejects_duplicate_or_malformed_session_evidence(observations):
    with pytest.raises(EconomicDegradationError):
        evaluate_economic_degradation(
            strategy_id="momentum-v2", model_sha256=MODEL_SHA,
            initial_success_receipt_sha256=SUCCESS_RECEIPT,
            observations=observations,
            policy=EconomicDegradationPolicy(5, 0, 1.96),
        )


def test_deallocation_enters_durable_safe_hold_and_binds_decision_digest(tmp_path):
    path = tmp_path / "champion.sqlite3"
    store = ChampionGovernanceStore(path)
    safe = ChampionPolicy("momentum-v2", MODEL_SHA, 0.02, 0.20)
    store.initialize(safe, now=NOW)
    decision = _evaluate([-2.0] * 8)
    state = apply_economic_degradation_rollback(
        store, decision, transition_id="net-value-degraded", now=NOW + timedelta(minutes=1),
    )
    assert state.execution_mode == "SAFE_HOLD"
    assert not state.entries_allowed
    assert store.events()[-1]["trigger"] == "NET_VALUE_DEGRADATION"
    assert store.events()[-1]["evidence_manifest_sha256"] == decision.report_sha256
    store.close()

    restarted = ChampionGovernanceStore(path)
    assert restarted.state() == state
    assert restarted.events()[-1]["trigger"] == "NET_VALUE_DEGRADATION"
    restarted.close()


def test_rollback_rejects_non_degraded_stale_champion_and_bad_hash(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "champion.sqlite3")
    store.initialize(ChampionPolicy("momentum-v2", MODEL_SHA, 0.02, 0.20), now=NOW)
    with pytest.raises(EconomicDegradationError, match="DEGRADED/DEALLOCATE"):
        apply_economic_degradation_rollback(
            store, _evaluate([2.0] * 8), transition_id="healthy", now=NOW,
        )

    with pytest.raises(EconomicDegradationError, match="active paper champion"):
        apply_economic_degradation_rollback(
            store,
            evaluate_economic_degradation(
                strategy_id="other-strategy", model_sha256=MODEL_SHA,
                initial_success_receipt_sha256=SUCCESS_RECEIPT,
                observations=_rows([-2.0] * 8),
                policy=EconomicDegradationPolicy(5, 0, 1.96),
            ),
            transition_id="other-strategy", now=NOW,
        )
    store.close()


def test_governance_requires_degradation_evidence_digest(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "champion.sqlite3")
    store.initialize(ChampionPolicy("momentum-v2", MODEL_SHA, 0.02, 0.20), now=NOW)
    with pytest.raises(ChampionGovernanceError, match="degradation decision digest"):
        store.automatic_rollback(
            transition_id="missing-digest", trigger="NET_VALUE_DEGRADATION", now=NOW,
            active_order_count=0, unknown_order_count=0,
        )
    store.close()


def test_policy_and_initial_receipt_are_validated():
    with pytest.raises(EconomicDegradationError, match="HAC lag"):
        EconomicDegradationPolicy(4, 4, 1.96)
    with pytest.raises(EconomicDegradationError, match="receipt"):
        _evaluate([-1.0] * 5, receipt="not-a-digest")
