from datetime import datetime, timedelta, timezone
from decimal import Decimal
from copy import deepcopy

import pytest

from financial_brain.learning.futures_lifecycle import (
    FuturesLifecycleError,
    VariationMarginSettlement,
    evaluate_futures_learning_state,
)
from financial_brain.portfolio.canonical_ledger import (
    AssetClass,
    CanonicalPortfolioLedger,
    EventKind,
    PortfolioEvent,
)


INSTRUMENT = "NFO:NIFTY-2026-12-31-FUT"
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
HASH = "a" * 64


def event(event_id, kind, *, occurred_at=NOW, **kwargs):
    return PortfolioEvent(
        account_id="paper-futures", sleeve_id="futures-sleeve", source_system="paper-futures-test",
        source_event_id=event_id, source_sha256=HASH, event_kind=kind,
        occurred_at=occurred_at.isoformat(), **kwargs,
    )


def vm_event(event_id, settlement_id, cash_delta, at):
    return event(event_id, EventKind.CASH_FLOW, occurred_at=at, cash_delta=str(cash_delta),
                 metadata={"cash_flow_type": "FUTURES_VARIATION_MARGIN", "settlement_id": settlement_id})


def test_vm_cash_plus_since_settlement_unrealized_avoids_double_count(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "futures.sqlite")
    open_time = NOW - timedelta(hours=2)
    last_vm = NOW - timedelta(minutes=5)
    settlements = (
        VariationMarginSettlement("vm-1", "vm-event-1", INSTRUMENT, Decimal("100"), Decimal("105"),
                                  Decimal("2"), Decimal("25"), Decimal("250"), HASH),
        VariationMarginSettlement("vm-2", "vm-event-2", INSTRUMENT, Decimal("105"), Decimal("103"),
                                  Decimal("2"), Decimal("25"), Decimal("-100"), HASH),
    )
    ledger.import_events([
        event("opening-cash", EventKind.CASH_FLOW, occurred_at=open_time, cash_delta="2000"),
        event("future-fill", EventKind.FILL, occurred_at=open_time, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, side="BUY", position_action="BUY", quantity="2",
              price="100", multiplier="25"),
        vm_event("vm-event-1", "vm-1", 250, open_time + timedelta(minutes=30)),
        vm_event("vm-event-2", "vm-2", -100, last_vm),
        event("future-mark", EventKind.MARK, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, price="104"),
    ])

    result = evaluate_futures_learning_state(
        instrument_id=INSTRUMENT, canonical_snapshot=ledger.snapshot("paper-futures"),
        canonical_events=tuple(ledger.events("paper-futures")), settlements=settlements,
        last_settlement_price=Decimal("103"), margin_required_inr=Decimal("1000"),
        available_collateral_inr=Decimal("2000"), stress_price=Decimal("90"),
        margin_addon_inr=Decimal("100"), as_of=NOW,
    )

    assert result.variation_margin_cash_inr == Decimal("150")
    assert result.unrealized_since_last_settlement_inr == Decimal("50")
    assert result.gross_position_pnl_inr == Decimal("200")
    assert result.canonical_cash_delta_inr == Decimal("150")
    assert result.stress_loss_inr == Decimal("700")
    assert result.stressed_margin_requirement_inr == Decimal("1800")
    assert result.learning_eligible is True
    assert result.broker_margin_observed is False
    assert len(result.state_sha256) == 64
    # Canonical mark-to-entry unrealized is 200; adding 150 VM would double-count 150.
    assert ledger.snapshot("paper-futures")["positions"][0]["unrealized_pnl"] == Decimal("200")


def test_short_futures_vm_sign_and_stress_breach_are_separate_gates(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "short-futures.sqlite")
    earlier = NOW - timedelta(hours=1)
    settlement = VariationMarginSettlement("short-vm", "short-vm-event", INSTRUMENT,
                                           Decimal("100"), Decimal("95"), Decimal("-1"),
                                           Decimal("10"), Decimal("50"), HASH)
    ledger.import_events([
        event("cash", EventKind.CASH_FLOW, occurred_at=earlier, cash_delta="1000"),
        event("short-fill", EventKind.FILL, occurred_at=earlier, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, side="SELL", position_action="SELL_SHORT", quantity="1",
              price="100", multiplier="10"),
        vm_event("short-vm-event", "short-vm", 50, NOW - timedelta(minutes=2)),
        event("mark", EventKind.MARK, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, price="96"),
    ])
    result = evaluate_futures_learning_state(
        instrument_id=INSTRUMENT, canonical_snapshot=ledger.snapshot("paper-futures"),
        canonical_events=tuple(ledger.events("paper-futures")), settlements=(settlement,),
        last_settlement_price=Decimal("95"), margin_required_inr=Decimal("200"),
        available_collateral_inr=Decimal("500"), stress_price=Decimal("110"),
        margin_addon_inr=Decimal("100"), as_of=NOW,
    )
    assert result.variation_margin_cash_inr == Decimal("50")
    assert result.unrealized_since_last_settlement_inr == Decimal("-10")
    assert result.stress_loss_inr == Decimal("140")
    assert result.stressed_margin_requirement_inr == Decimal("440")
    assert result.margin_gate_passed is True
    assert result.stress_gate_passed is True


def test_stress_collateral_shortfall_blocks_reward_even_when_margin_is_funded(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "stress-futures.sqlite")
    earlier = NOW - timedelta(hours=1)
    settlement = VariationMarginSettlement("vm", "vm-event", INSTRUMENT, Decimal("100"),
                                           Decimal("100"), Decimal("1"), Decimal("10"),
                                           Decimal("0"), HASH)
    ledger.import_events([
        event("cash", EventKind.CASH_FLOW, occurred_at=earlier, cash_delta="100"),
        event("fill", EventKind.FILL, occurred_at=earlier, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, side="BUY", position_action="BUY", quantity="1",
              price="100", multiplier="10"),
        vm_event("vm-event", "vm", 0, NOW - timedelta(minutes=2)),
        event("mark", EventKind.MARK, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, price="100"),
    ])
    result = evaluate_futures_learning_state(
        instrument_id=INSTRUMENT, canonical_snapshot=ledger.snapshot("paper-futures"),
        canonical_events=tuple(ledger.events("paper-futures")), settlements=(settlement,),
        last_settlement_price=Decimal("100"), margin_required_inr=Decimal("50"),
        available_collateral_inr=Decimal("50"), stress_price=Decimal("90"),
        margin_addon_inr=Decimal("20"), as_of=NOW,
    )
    assert result.margin_gate_passed is True
    assert result.stress_gate_passed is False
    assert result.learning_eligible is False


def test_vm_cash_mismatch_stale_mark_and_bad_settlement_chain_fail_closed(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "mismatch.sqlite")
    earlier = NOW - timedelta(hours=1)
    settlement = VariationMarginSettlement("vm", "vm-event", INSTRUMENT, Decimal("100"),
                                           Decimal("101"), Decimal("1"), Decimal("10"),
                                           Decimal("10"), HASH)
    ledger.import_events([
        event("cash", EventKind.CASH_FLOW, occurred_at=earlier, cash_delta="100"),
        event("fill", EventKind.FILL, occurred_at=earlier, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, side="BUY", position_action="BUY", quantity="1",
              price="100", multiplier="10"),
        vm_event("vm-event", "vm", 9, NOW - timedelta(minutes=2)),
        event("mark", EventKind.MARK, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, price="101"),
    ])
    with pytest.raises(FuturesLifecycleError, match="not reconciled"):
        evaluate_futures_learning_state(
            instrument_id=INSTRUMENT, canonical_snapshot=ledger.snapshot("paper-futures"),
            canonical_events=tuple(ledger.events("paper-futures")), settlements=(settlement,),
            last_settlement_price=Decimal("101"), margin_required_inr=Decimal("10"),
            available_collateral_inr=Decimal("100"), stress_price=Decimal("90"), as_of=NOW,
        )


def test_stale_futures_mark_and_unregistered_duplicate_vm_posting_fail_closed(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "duplicate-vm.sqlite")
    earlier = NOW - timedelta(hours=1)
    settlement = VariationMarginSettlement("vm", "vm-event", INSTRUMENT, Decimal("100"),
                                           Decimal("101"), Decimal("1"), Decimal("10"),
                                           Decimal("10"), HASH)
    ledger.import_events([
        event("cash", EventKind.CASH_FLOW, occurred_at=earlier, cash_delta="100"),
        event("fill", EventKind.FILL, occurred_at=earlier, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, side="BUY", position_action="BUY", quantity="1",
              price="100", multiplier="10"),
        vm_event("vm-event", "vm", 10, NOW - timedelta(minutes=2)),
        event("mark", EventKind.MARK, asset_class=AssetClass.FUTURE,
              instrument_id=INSTRUMENT, price="101"),
    ])
    base_snapshot = ledger.snapshot("paper-futures")
    stale_snapshot = deepcopy(base_snapshot)
    stale_snapshot["positions"][0]["mark_at"] = (NOW - timedelta(minutes=2)).isoformat()
    inputs = {
        "instrument_id": INSTRUMENT, "canonical_events": tuple(ledger.events("paper-futures")),
        "settlements": (settlement,), "last_settlement_price": Decimal("101"),
        "margin_required_inr": Decimal("10"), "available_collateral_inr": Decimal("100"),
        "stress_price": Decimal("90"), "as_of": NOW,
    }
    with pytest.raises(FuturesLifecycleError, match="stale"):
        evaluate_futures_learning_state(canonical_snapshot=stale_snapshot, **inputs)

    ledger.append(vm_event("vm-duplicate", "vm", 10, NOW - timedelta(minutes=1)))
    with pytest.raises(FuturesLifecycleError, match="event set differs"):
        evaluate_futures_learning_state(
            canonical_snapshot=ledger.snapshot("paper-futures"),
            canonical_events=tuple(ledger.events("paper-futures")), **{k: v for k, v in inputs.items()
                                                                          if k != "canonical_events"},
        )
