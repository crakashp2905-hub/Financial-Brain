from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.learning.action_reward import (
    ActionGrossAttribution,
    ActionRewardError,
    build_episode_action_rewards,
)
from financial_brain.learning.posted_cost_attribution import ActionCostAttribution
from financial_brain.portfolio.canonical_ledger import CanonicalPortfolioLedger, EventKind, PortfolioEvent
from financial_brain.portfolio.equity_reconciliation import reconcile_account_equity


ACCOUNT = "action-reward"
START = datetime(2026, 11, 20, 9, tzinfo=timezone.utc)
END = datetime(2026, 11, 20, 15, tzinfo=timezone.utc)
HASH = "a" * 64


def _append(ledger, event_id, kind, when, **kwargs):
    ledger.append(PortfolioEvent(
        account_id=ACCOUNT, sleeve_id="paper", source_system="unit-test",
        source_event_id=event_id, source_sha256=HASH, event_kind=kind,
        occurred_at=when.isoformat(), **kwargs))


def _canonical_report(path):
    ledger = CanonicalPortfolioLedger(path)
    _append(ledger, "opening", EventKind.CASH_FLOW, START - timedelta(minutes=1),
            cash_delta=10000, metadata={"cash_flow_type": "OPENING_BALANCE"})
    _append(ledger, "fee", EventKind.FEE, END - timedelta(minutes=1), cash_delta=-10)
    report = reconcile_account_equity(
        ledger=ledger, account_id=ACCOUNT, opening_as_of=START, closing_as_of=END,
        reported_net_pnl_inr=Decimal("-10"))
    assert report.reconciled
    return report


def _cost(action_id="a1", amount=Decimal("10")):
    return ActionCostAttribution(
        action_id=action_id, order_ids=("o1",), posted_costs_inr=amount,
        fee_components_inr={"brokerage": amount}, price_effects_embedded_in_equity=(),
        separate_reward_deduction_inr=Decimal(0), equity_costs_applied_once=True,
        report_sha256="b" * 64)


def test_action_rewards_double_entry_reconcile_to_canonical_episode_pnl(tmp_path):
    report = _canonical_report(tmp_path / "ledger.sqlite")
    result = build_episode_action_rewards(
        episode_id="episode-1", canonical_report=report,
        gross_attributions=(
            ActionGrossAttribution("a1", Decimal("100"), "c" * 64),
            ActionGrossAttribution("a2", Decimal("-100"), "d" * 64),
        ),
        cost_attributions=(_cost(),),
    )
    assert [action.net_reward_inr for action in result.actions] == [Decimal("90"), Decimal("-100")]
    assert result.canonical_net_pnl_inr == Decimal("-10.00")
    assert result.reconciled_difference_inr == 0
    assert result.reward_eligible is True
    assert len(result.report_sha256) == 64


def test_action_reward_rejects_dropped_pnl_and_duplicate_action_ids(tmp_path):
    report = _canonical_report(tmp_path / "ledger.sqlite")
    with pytest.raises(ActionRewardError, match="do not reconcile"):
        build_episode_action_rewards(
            episode_id="episode-1", canonical_report=report,
            gross_attributions=(ActionGrossAttribution("a1", Decimal(0), "c" * 64),),
            cost_attributions=(),
        )
    with pytest.raises(ActionRewardError, match="must be unique"):
        build_episode_action_rewards(
            episode_id="episode-1", canonical_report=report,
            gross_attributions=(
                ActionGrossAttribution("a1", Decimal(0), "c" * 64),
                ActionGrossAttribution("a1", Decimal(0), "d" * 64),
            ),
            cost_attributions=(),
        )


def test_action_reward_compares_unrounded_reconciliation_difference(tmp_path):
    report = _canonical_report(tmp_path / "ledger.sqlite")
    with pytest.raises(ActionRewardError, match="do not reconcile"):
        build_episode_action_rewards(
            episode_id="episode-1", canonical_report=report,
            gross_attributions=(ActionGrossAttribution("a1", Decimal("-9.986"), "c" * 64),),
            cost_attributions=(), tolerance_inr=Decimal("0.01"),
        )
def test_action_reward_cannot_deduct_cost_twice_or_accept_cost_without_action(tmp_path):
    report = _canonical_report(tmp_path / "ledger.sqlite")
    bad_cost = ActionCostAttribution(
        action_id="a1", order_ids=("o1",), posted_costs_inr=Decimal("10"),
        fee_components_inr={}, price_effects_embedded_in_equity=(),
        separate_reward_deduction_inr=Decimal("10"), equity_costs_applied_once=False,
        report_sha256="b" * 64)
    with pytest.raises(ActionRewardError, match="applied once"):
        build_episode_action_rewards(
            episode_id="episode-1", canonical_report=report,
            gross_attributions=(ActionGrossAttribution("a1", Decimal(0), "c" * 64),),
            cost_attributions=(bad_cost,),
        )
    with pytest.raises(ActionRewardError, match="without gross attribution"):
        build_episode_action_rewards(
            episode_id="episode-1", canonical_report=report,
            gross_attributions=(), cost_attributions=(_cost(),),
        )
