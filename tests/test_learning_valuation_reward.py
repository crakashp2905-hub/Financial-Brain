from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.learning.event_stream import LearningEventKind, LearningEventStream
from financial_brain.forward_edge.clock import FixedClock
from financial_brain.learning.valuation_reward import ValuationRewardError, valuation_reward_event
from financial_brain.portfolio.canonical_ledger import CanonicalPortfolioLedger, EventKind, PortfolioEvent
from financial_brain.portfolio.equity_reconciliation import reconcile_account_equity


ACCOUNT = "paper-learning"
START = datetime(2026, 11, 20, 9, tzinfo=timezone.utc)
END = datetime(2026, 11, 20, 15, tzinfo=timezone.utc)
HASH = "a" * 64


def add(ledger, event_id, kind, when, **kwargs):
    ledger.append(PortfolioEvent(
        account_id=ACCOUNT, sleeve_id="paper", source_system="paper-test",
        source_event_id=event_id, source_sha256=HASH, event_kind=kind,
        occurred_at=when.isoformat(), **kwargs))


def reconciled_report(path):
    ledger = CanonicalPortfolioLedger(path)
    add(ledger, "opening", EventKind.CASH_FLOW, START - timedelta(minutes=1),
        cash_delta=100000, metadata={"cash_flow_type": "OPENING_BALANCE"})
    add(ledger, "distribution", EventKind.CASH_FLOW, START + timedelta(hours=1),
        cash_delta=100, metadata={"flow_type": "DISTRIBUTION"})
    add(ledger, "fee", EventKind.FEE, END - timedelta(minutes=1), cash_delta=-10)
    report = reconcile_account_equity(
        ledger=ledger, account_id=ACCOUNT, opening_as_of=START, closing_as_of=END,
        reported_net_pnl_inr=Decimal("90"))
    return ledger, report


def test_reward_is_emitted_at_valuation_and_available_only_after_reconciliation(tmp_path):
    ledger, report = reconciled_report(tmp_path / "portfolio.sqlite")
    available = END + timedelta(seconds=2)
    reward = valuation_reward_event(
        report, ledger=ledger, clock=FixedClock(available))
    assert reward.kind is LearningEventKind.VALUATION_REWARD
    assert reward.event_time_utc == END
    assert reward.available_at_utc == available
    assert reward.payload["net_investment_reward_inr"] == "90.00"
    assert reward.payload["external_flows_inr"] == "0.00"
    stream = LearningEventStream(tmp_path / "learning.sqlite")
    try:
        assert stream.append(reward)
        assert stream.append(reward) is False
        assert stream.records()[0]["kind"] == "VALUATION_REWARD"
        assert stream.verify()["integrity"] == "VALID"
    finally:
        stream.close()


def test_reward_refuses_prevaluation_availability_and_stale_report(tmp_path):
    ledger, report = reconciled_report(tmp_path / "portfolio.sqlite")
    with pytest.raises(ValuationRewardError, match="before its closing valuation"):
        valuation_reward_event(report, ledger=ledger,
                               clock=FixedClock(END - timedelta(seconds=1)))
    add(ledger, "backdated-fee", EventKind.FEE, END - timedelta(seconds=30), cash_delta=-1)
    with pytest.raises(ValuationRewardError, match="current reconciled valuation"):
        valuation_reward_event(report, ledger=ledger, clock=FixedClock(END + timedelta(seconds=2)))
