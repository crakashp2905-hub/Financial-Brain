from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.learning.event_stream import LearningEventKind, LearningEventStream
from financial_brain.forward_edge.clock import FixedClock
from financial_brain.learning.valuation_reward import ValuationRewardError, valuation_reward_event
from financial_brain.portfolio.canonical_ledger import (
    AssetClass, CanonicalPortfolioLedger, EventKind, PortfolioEvent,
)
from financial_brain.portfolio.equity_reconciliation import (
    reconcile_account_equity,
)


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


def test_reward_uses_reconciled_adverse_open_mark_not_reported_fake_win(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "portfolio.sqlite")
    add(ledger, "opening", EventKind.CASH_FLOW, START - timedelta(minutes=1),
        cash_delta=100000, metadata={"cash_flow_type": "OPENING_BALANCE"})
    add(ledger, "buy", EventKind.FILL, START + timedelta(minutes=1),
        asset_class=AssetClass.EQUITY, instrument_id="NSE:INFY", side="BUY",
        position_action="BUY", quantity=10, price=100)
    add(ledger, "adverse-mark", EventKind.MARK, END - timedelta(minutes=1),
        asset_class=AssetClass.EQUITY, instrument_id="NSE:INFY", price=90,
        metadata={"mark_at": (END - timedelta(minutes=1)).isoformat()})
    opening = ledger.snapshot(ACCOUNT, as_of=START.isoformat())
    closing = ledger.snapshot(ACCOUNT, as_of=END.isoformat())
    assert opening["projection_complete"] and closing["projection_complete"]
    assert opening["pnl_promotion_gate"]["status"] == "ELIGIBLE_FOR_REVIEW"
    assert closing["pnl_promotion_gate"]["status"] == "ELIGIBLE_FOR_REVIEW"

    # Caller-reported P&L is intentionally a fabricated win; eligibility and reward
    # derive from the canonical opening/closing equity and the adverse open mark.
    fabricated = reconcile_account_equity(
        ledger=ledger, account_id=ACCOUNT, opening_as_of=START, closing_as_of=END,
        reported_net_pnl_inr=Decimal("5000"))
    assert fabricated.reconciled is False
    with pytest.raises(ValuationRewardError, match="current reconciled valuation"):
        valuation_reward_event(fabricated, ledger=ledger,
                               clock=FixedClock(END + timedelta(seconds=1)))

    # Use an independent ledger for the valid reward because registry receipts are
    # immutable per report and the failed fabricated report remains an audit record.
    ledger = CanonicalPortfolioLedger(tmp_path / "valid-portfolio.sqlite")
    add(ledger, "opening", EventKind.CASH_FLOW, START - timedelta(minutes=1),
        cash_delta=100000, metadata={"cash_flow_type": "OPENING_BALANCE"})
    add(ledger, "buy", EventKind.FILL, START + timedelta(minutes=1),
        asset_class=AssetClass.EQUITY, instrument_id="NSE:INFY", side="BUY",
        position_action="BUY", quantity=10, price=100)
    add(ledger, "adverse-mark", EventKind.MARK, END - timedelta(minutes=1),
        asset_class=AssetClass.EQUITY, instrument_id="NSE:INFY", price=90)
    assert ledger.snapshot(ACCOUNT, as_of=START.isoformat())["projection_complete"]
    assert ledger.snapshot(ACCOUNT, as_of=END.isoformat())["projection_complete"]
    report = reconcile_account_equity(
        ledger=ledger, account_id=ACCOUNT, opening_as_of=START, closing_as_of=END,
        reported_net_pnl_inr=Decimal("-100"))
    assert report.reconciled is True, (report.blockers, report.difference_inr,
                                       report.net_investment_pnl_inr, report.opening_equity_inr,
                                       report.closing_equity_inr)
    assert report.net_investment_pnl_inr == Decimal("-100.00")
    reward = valuation_reward_event(report, ledger=ledger,
                                   clock=FixedClock(END + timedelta(seconds=1)))
    assert reward.payload["net_investment_reward_inr"] == "-100.00"


def test_reward_replay_after_crash_does_not_duplicate_or_change_reward(tmp_path):
    ledger, report = reconciled_report(tmp_path / "portfolio.sqlite")
    available = END + timedelta(seconds=2)
    reward = valuation_reward_event(report, ledger=ledger, clock=FixedClock(available))
    stream_path = tmp_path / "learning.sqlite"

    first = LearningEventStream(stream_path)
    assert first.append(reward) is True
    first.close()  # simulate process stop after durable append

    reopened = LearningEventStream(stream_path)
    try:
        replayed = valuation_reward_event(report, ledger=ledger, clock=FixedClock(available))
        assert replayed.event_id == reward.event_id
        assert replayed.event_sha256 == reward.event_sha256
        assert reopened.append(replayed) is False
        assert len(reopened.records()) == 1
        assert reopened.verify()["integrity"] == "VALID"
    finally:
        reopened.close()


def test_incomplete_open_position_cannot_be_hidden_from_reward(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "portfolio.sqlite")
    add(ledger, "opening", EventKind.CASH_FLOW, START - timedelta(minutes=1),
        cash_delta=100000, metadata={"cash_flow_type": "OPENING_BALANCE"})
    add(ledger, "buy", EventKind.FILL, START + timedelta(minutes=1),
        asset_class=AssetClass.EQUITY, instrument_id="NSE:INFY", side="BUY",
        position_action="BUY", quantity=10, price=100)
    assert ledger.snapshot(ACCOUNT, as_of=END.isoformat())["projection_complete"] is False
    report = reconcile_account_equity(
        ledger=ledger, account_id=ACCOUNT, opening_as_of=START, closing_as_of=END,
        reported_net_pnl_inr=Decimal("10000"))
    assert report.reconciled is False
    assert report.blockers
    with pytest.raises(ValuationRewardError, match="current reconciled valuation"):
        valuation_reward_event(report, ledger=ledger,
                               clock=FixedClock(END + timedelta(seconds=1)))
