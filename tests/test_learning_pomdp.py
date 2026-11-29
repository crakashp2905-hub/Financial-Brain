from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.learning.pomdp import (
    DataHealth,
    PolicyAction,
    PolicyChoice,
    POMDPError,
    RealizedTransition,
    TradingObservation,
    project_policy_action,
)
from financial_brain.kernel.trade_admissibility import DecisionReason, DecisionState, TradeDecision


NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)


def ref(identifier: str, available: datetime = NOW) -> EvidenceRef:
    return EvidenceRef(identifier, "a" * 64, available, "kite-paper")


def observation(identifier: str, at: datetime = NOW, **changes) -> TradingObservation:
    values = {
        "observation_id": identifier, "observed_at_utc": at,
        "market_features": {"nifty_return_5m": 0.002, "spread_bps": 8.0},
        "holdings": {"NSE:INFY": Decimal("2")}, "cash_inr": Decimal("250000"),
        "drawdown_fraction": 0.03, "outstanding_orders": ("order-1",),
        "remaining_time_seconds": 1200, "data_health": DataHealth.HEALTHY,
        "model_uncertainty": {"return_std": 0.01}, "evidence": (ref(identifier, at),),
    }
    values.update(changes)
    return TradingObservation(**values)


def test_observation_captures_point_in_time_financial_and_health_state_immutably():
    source = {"volatility": 0.2}
    state = observation("obs-1", market_features=source)
    digest = state.state_sha256
    source["volatility"] = 0.9
    assert state.market_features["volatility"] == 0.2
    assert state.state_sha256 == digest
    assert state.payload()["data_health"] == "HEALTHY"


def test_future_evidence_is_not_visible_to_the_policy():
    with pytest.raises(POMDPError, match="unavailable at decision time"):
        observation("obs-1", evidence=(ref("future", NOW + timedelta(seconds=1)),))


def test_policy_must_keep_abstention_in_action_support_and_cannot_force_order():
    state = observation("obs-1")
    with pytest.raises(POMDPError, match="ABSTAIN must always remain"):
        PolicyChoice(PolicyAction.ENTER_LONG, (PolicyAction.ENTER_LONG,), "EDGE").validate_for(state)
    with pytest.raises(POMDPError, match="outside eligible"):
        PolicyChoice(PolicyAction.ENTER_LONG, (PolicyAction.ABSTAIN,), "EDGE",
                     "NSE:INFY", Decimal(1)).validate_for(state)


def test_close_action_is_bound_to_existing_observed_position_and_size():
    state = observation("obs-1")
    action = PolicyChoice(PolicyAction.CLOSE_POSITION,
                          (PolicyAction.ABSTAIN, PolicyAction.CLOSE_POSITION), "SESSION_FLATTEN",
                          "NSE:INFY", Decimal(2), "position-1")
    action.validate_for(state)
    too_large = PolicyChoice(PolicyAction.CLOSE_POSITION,
                             (PolicyAction.ABSTAIN, PolicyAction.CLOSE_POSITION), "SESSION_FLATTEN",
                             "NSE:INFY", Decimal(3), "position-1")
    with pytest.raises(POMDPError, match="exceeds the observed open position"):
        too_large.validate_for(state)


def test_transition_waits_for_later_observation_and_records_after_cost_reward():
    state = observation("obs-1")
    next_state = observation("obs-2", NOW + timedelta(minutes=1))
    choice = PolicyChoice(PolicyAction.ENTER_LONG,
                          (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG), "NET_EDGE_POSITIVE",
                          "NSE:INFY", Decimal(1))
    transition = RealizedTransition(state, choice, next_state,
                                    NOW + timedelta(minutes=1), Decimal("150"), Decimal("12"),
                                    ref("fill-and-costs", NOW + timedelta(minutes=1)))
    record = transition.machine_record()
    assert record["net_reward_inr"] == "138"
    assert record["promotion_authority"] is False


def test_abstention_has_no_realized_trade_reward_and_no_future_state_leak():
    state = observation("obs-1")
    next_state = observation("obs-2", NOW + timedelta(minutes=1))
    choice = PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,), "STALE_OR_UNCERTAIN")
    with pytest.raises(POMDPError, match="non-order actions"):
        RealizedTransition(state, choice, next_state, NOW + timedelta(minutes=1),
                           Decimal("1"), Decimal("0"), ref("fake-fill", NOW + timedelta(minutes=1)))
    with pytest.raises(POMDPError, match="must follow the policy decision"):
        RealizedTransition(state, choice, observation("obs-same"), NOW,
                           Decimal("0"), Decimal("0"), ref("no-trade", NOW))


def test_risk_governor_scales_entry_to_feasible_whole_lots():
    state = observation("obs-1")
    choice = PolicyChoice(PolicyAction.ENTER_LONG,
                          (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG), "TARGET_EXPOSURE",
                          "NSE:INFY", Decimal(5))
    risk = TradeDecision(DecisionState.TRADE, (), "b" * 64, Decimal("250"),
                         Decimal("20"), "c" * 64)
    projected = project_policy_action(
        choice, state, risk_decision=risk, instrument_eligible=True,
        reference_price_inr=Decimal("100"), max_feasible_quantity=Decimal("3.5"),
        lot_size=Decimal("1"), gate_evidence=ref("risk-verdict"),
    )
    assert projected.action is PolicyAction.ENTER_LONG
    assert projected.quantity == Decimal("3")
    assert projected.requested_quantity == Decimal("5")
    assert projected.reason_codes == ("SIZE_PROJECTED_BY_RISK_GOVERNOR",)
    assert projected.physical_execution_authorized is False


@pytest.mark.parametrize("state, capacity, expected_reason", [
    (DecisionState.REJECT, Decimal("5"), "NO_EDGE"),
    (DecisionState.TRADE, Decimal("0.5"), "NO_FEASIBLE_WHOLE_LOT"),
])
def test_risk_governor_denies_or_abstains_when_action_is_not_feasible(state, capacity, expected_reason):
    observation_state = observation("obs-1")
    choice = PolicyChoice(PolicyAction.ENTER_LONG,
                          (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG), "TARGET_EXPOSURE",
                          "NSE:INFY", Decimal(2))
    reasons = (DecisionReason.NO_EDGE,) if state is DecisionState.REJECT else ()
    risk = TradeDecision(state, reasons, "b" * 64, Decimal("-1"), Decimal("20"), "c" * 64)
    projected = project_policy_action(
        choice, observation_state, risk_decision=risk, instrument_eligible=True,
        reference_price_inr=Decimal("100"), max_feasible_quantity=capacity,
        lot_size=Decimal("1"), gate_evidence=ref("risk-verdict"),
    )
    assert projected.action is PolicyAction.ABSTAIN
    assert projected.quantity is None
    assert expected_reason in projected.reason_codes
