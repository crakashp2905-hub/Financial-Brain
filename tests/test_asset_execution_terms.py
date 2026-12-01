from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.forward_edge.asset_execution_terms import (
    AssetExecutionTerms,
    AssetExecutionTermsError,
    ExecutionIntentEconomics,
    LiquidityBasis,
    assess_execution_economics,
)
from financial_brain.portfolio.canonical_ledger import AssetClass


DAY = date(2026, 11, 30)
NOW = datetime(2026, 11, 30, 9, 15, tzinfo=timezone.utc)
HASH = "a" * 64


def terms(asset_class, *, step="1", delay=1, unit_floor="0.1"):
    return AssetExecutionTerms(
        instrument_id=f"TEST:{asset_class.value}", asset_class=asset_class,
        liquidity_basis=basis(asset_class),
        effective_from=date(2026, 1, 1), effective_to=None,
        quantity_increment=Decimal(step), minimum_notional_inr=Decimal("100"),
        maximum_participation_fraction=Decimal("0.1"), minimum_order_cost_inr=Decimal("2"),
        minimum_cost_per_quantity_unit_inr=Decimal(unit_floor),
        modeled_execution_delay=timedelta(seconds=delay),
        source_ref="test-source", source_sha256=HASH)


def intent(asset_class, *, quantity="10", price="100", volume="1000", cost="1"):
    return ExecutionIntentEconomics(
        intent_id="intent-1", instrument_id=f"TEST:{asset_class.value}",
        asset_class=asset_class, liquidity_basis=basis(asset_class), decision_at=NOW,
        requested_quantity=Decimal(quantity), reference_price_inr=Decimal(price),
        observed_volume_quantity=Decimal(volume), liquidity_evidence_sha256=HASH,
        modeled_cost_inr=Decimal(cost))


def basis(asset_class):
    if asset_class in {AssetClass.OPTION, AssetClass.FUTURE}:
        return LiquidityBasis.CONTRACT_UNITS
    if asset_class is AssetClass.MUTUAL_FUND:
        return LiquidityBasis.SUBSCRIPTION_CAPACITY
    return LiquidityBasis.TRADED_UNITS


@pytest.mark.parametrize("asset_class", list(AssetClass))
def test_common_execution_receipt_keeps_size_participation_cost_and_delay_distinct(asset_class):
    unit = "0.001" if asset_class is AssetClass.MUTUAL_FUND else "1"
    quantity = "10" if asset_class is not AssetClass.MUTUAL_FUND else "10.000"
    contract_step = "25" if asset_class in {AssetClass.OPTION, AssetClass.FUTURE} else unit
    if contract_step == "25":
        quantity = "25"
    item = intent(asset_class, quantity=quantity, volume="1000" if quantity != "25" else "2500")
    receipt = assess_execution_economics(
        intent=item, terms=terms(asset_class, step=contract_step, delay=5), trade_date=DAY)
    assert receipt.intended_notional_inr == item.requested_quantity * item.reference_price_inr
    assert receipt.participation_fraction == item.requested_quantity / item.observed_volume_quantity
    assert receipt.modeled_cost_inr == Decimal("1")
    assert receipt.minimum_cost_floor_inr == max(
        Decimal("2"), item.requested_quantity * Decimal("0.1"))
    assert receipt.conservative_cost_inr == receipt.minimum_cost_floor_inr
    assert receipt.modeled_execution_delay_seconds == 5
    assert len(receipt.terms_sha256) == len(receipt.receipt_sha256) == 64


def test_equity_contract_and_intended_notional_reject_broken_steps_and_participation():
    equity = AssetClass.EQUITY
    with pytest.raises(AssetExecutionTermsError, match="lot/precision"):
        assess_execution_economics(
            intent=intent(equity, quantity="1.5"), terms=terms(equity), trade_date=DAY)
    with pytest.raises(AssetExecutionTermsError, match="participation"):
        assess_execution_economics(
            intent=intent(equity, quantity="200", volume="1000"),
            terms=terms(equity), trade_date=DAY)
    with pytest.raises(AssetExecutionTermsError, match="below the asset minimum"):
        assess_execution_economics(
            intent=intent(equity, quantity="1", price="10"),
            terms=terms(equity), trade_date=DAY)


def test_derivatives_require_source_specific_lot_size_and_terms_date():
    future = AssetClass.FUTURE
    with pytest.raises(AssetExecutionTermsError, match="lot/precision"):
        assess_execution_economics(
            intent=intent(future, quantity="30", volume="2500"),
            terms=terms(future, step="25"), trade_date=DAY)
    with pytest.raises(AssetExecutionTermsError, match="not effective"):
        assess_execution_economics(
            intent=intent(future, quantity="25", volume="2500"),
            terms=terms(future, step="25"), trade_date=date(2025, 12, 31))


def test_missing_liquidity_evidence_is_rejected_at_intent_boundary():
    with pytest.raises(AssetExecutionTermsError, match="liquidity evidence hash"):
        ExecutionIntentEconomics(
            intent_id="intent-1", instrument_id="TEST:EQUITY", asset_class=AssetClass.EQUITY,
        liquidity_basis=LiquidityBasis.TRADED_UNITS, decision_at=NOW,
        requested_quantity=Decimal(10), reference_price_inr=Decimal(100),
            observed_volume_quantity=Decimal(1000), liquidity_evidence_sha256="bad",
            modeled_cost_inr=Decimal(1))


def test_mutual_fund_participation_uses_subscription_capacity_not_market_volume():
    fund = AssetClass.MUTUAL_FUND
    request = ExecutionIntentEconomics(
        intent_id="intent-mf", instrument_id="TEST:MUTUAL_FUND", asset_class=fund,
        liquidity_basis=LiquidityBasis.TRADED_UNITS, decision_at=NOW,
        requested_quantity=Decimal("10"), reference_price_inr=Decimal("100"),
        observed_volume_quantity=Decimal("1000"), liquidity_evidence_sha256=HASH,
        modeled_cost_inr=Decimal("1"))
    with pytest.raises(AssetExecutionTermsError, match="liquidity evidence basis"):
        assess_execution_economics(intent=request, terms=terms(fund), trade_date=DAY)
