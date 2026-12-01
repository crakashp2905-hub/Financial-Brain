"""Emit causal account reward events from current canonical equity reconciliations."""
from __future__ import annotations

from decimal import Decimal

from financial_brain.forward_edge.clock import ClockProvider, SystemClock, capture_local_time
from financial_brain.learning.event_stream import LearningEvent, LearningEventKind
from financial_brain.portfolio.canonical_ledger import CanonicalPortfolioLedger
from financial_brain.portfolio.equity_reconciliation import (
    EquityReconciliation,
    EquityReconciliationRegistry,
    require_reconciled,
)


class ValuationRewardError(ValueError):
    """A portfolio valuation cannot safely produce a learning reward."""


def valuation_reward_event(
    report: EquityReconciliation, *, ledger: CanonicalPortfolioLedger,
    clock: ClockProvider | None = None,
) -> LearningEvent:
    """Build a net P&L reward only from a current, reconciled, persisted ledger report.

    The event time is the closing valuation cutoff. Availability is read from an injectable
    local clock after reconciliation; replay must explicitly provide its simulated clock.
    External deposits/withdrawals are excluded by the canonical report, while fills,
    distributions and recorded costs remain in its reconciled investment P&L.
    """
    if not isinstance(report, EquityReconciliation) or not isinstance(ledger, CanonicalPortfolioLedger):
        raise ValuationRewardError("canonical equity report and portfolio ledger are required")
    available_at_utc = capture_local_time(clock or SystemClock(), label="reward availability time")
    available = available_at_utc.astimezone(report.closing_as_of.tzinfo)
    if available < report.closing_as_of:
        raise ValuationRewardError("valuation reward cannot be available before its closing valuation")
    try:
        require_reconciled(report, registry=EquityReconciliationRegistry(ledger.path), ledger=ledger)
    except (ValueError, OSError) as exc:
        raise ValuationRewardError("only a current reconciled valuation can emit learning reward") from exc
    required = (report.opening_equity_inr, report.closing_equity_inr,
                report.external_flows_inr, report.net_investment_pnl_inr,
                report.event_sha256, report.opening_snapshot_sha256,
                report.closing_snapshot_sha256)
    if any(value is None for value in required):
        raise ValuationRewardError("equity report is missing valuation or ledger evidence")
    assert report.net_investment_pnl_inr is not None
    reward = Decimal(report.net_investment_pnl_inr)
    evidence_hash = report.report_sha256
    payload = {
        "account_id": report.account_id,
        "opening_as_of_utc": report.opening_as_of.isoformat(),
        "closing_as_of_utc": report.closing_as_of.isoformat(),
        "opening_equity_inr": str(report.opening_equity_inr),
        "closing_equity_inr": str(report.closing_equity_inr),
        "external_flows_inr": str(report.external_flows_inr),
        "net_investment_reward_inr": str(reward),
        "reconciliation_report_sha256": report.report_sha256,
        "ledger_event_sha256": report.event_sha256,
        "opening_snapshot_sha256": report.opening_snapshot_sha256,
        "closing_snapshot_sha256": report.closing_snapshot_sha256,
        "promotion_authority": False,
    }
    return LearningEvent(
        event_id=f"valuation-reward:{report.report_sha256}",
        kind=LearningEventKind.VALUATION_REWARD,
        instrument_id=f"PORTFOLIO:{report.account_id}",
        event_time_utc=report.closing_as_of,
        available_at_utc=available,
        source_id="CANONICAL_PORTFOLIO_EQUITY_RECONCILIATION",
        source_sha256=evidence_hash,
        payload=payload,
    )


__all__ = ["ValuationRewardError", "valuation_reward_event"]
