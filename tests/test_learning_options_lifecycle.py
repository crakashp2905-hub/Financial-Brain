from datetime import date, datetime, timedelta, timezone
from copy import deepcopy
from decimal import Decimal

import pytest

from financial_brain.forward_edge.options_attribution import (
    OptionTradeBridgeInput,
    decompose_option_trade_pnl,
)
from financial_brain.learning.options_lifecycle import (
    OptionsLifecycleLearningError,
    assess_option_package_for_learning,
)
from financial_brain.paper.derivatives_subledger import (
    DerivativesSubledger,
    OptionContract,
    OptionLegOrder,
)
from financial_brain.portfolio.canonical_ledger import (
    AssetClass,
    CanonicalPortfolioLedger,
    EventKind,
    PortfolioEvent,
)
from financial_brain.portfolio.derivatives_adapter import import_derivatives_package


NOW = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
EXPIRY = date(2026, 12, 24)
HASH = "a" * 64
CONTRACTS = ("NIFTY-100-CE", "NIFTY-110-CE")


def open_spread(db, *, fill_short=True):
    legs = (
        OptionLegOrder("long", OptionContract(CONTRACTS[0], "NIFTY", "CE", Decimal("100"),
                                               EXPIRY, 50, "CASH", HASH), "BUY", 50),
        OptionLegOrder("short", OptionContract(CONTRACTS[1], "NIFTY", "CE", Decimal("110"),
                                                EXPIRY, 50, "CASH", HASH), "SELL", 50),
    )
    db.create_package(package_id="spread-1", account_id="paper-1", structure="DEBIT_VERTICAL",
                      legs=legs, created_at=NOW - timedelta(days=2))
    fills = zip(legs, ("10", "4"), strict=True) if fill_short else ((legs[0], "10"),)
    for leg, price in fills:
        db.record_fill(package_id="spread-1", event_id=f"fill-{leg.leg_id}", leg_id=leg.leg_id,
                       side=leg.side, quantity=50, price=Decimal(price), occurred_at=NOW,
                       quote_event_id=f"quote-{leg.leg_id}", quote_observed_at=NOW - timedelta(seconds=2),
                       quote_available_at=NOW - timedelta(seconds=1), quote_evidence_sha256=HASH)


def import_and_mark(db, ledger, *, at=NOW):
    import_derivatives_package(db, ledger, "spread-1")
    for contract_id, mark in zip(CONTRACTS, ("12", "3"), strict=True):
        ledger.append(PortfolioEvent(
            account_id="paper-1", sleeve_id="spread-1", source_system="paper.option_marks",
            source_event_id=f"mark-{contract_id}", source_sha256="b" * 64,
            event_kind=EventKind.MARK, occurred_at=at.isoformat(), asset_class=AssetClass.OPTION,
            instrument_id=contract_id, price=Decimal(mark), evidence_class="LOCAL_PAPER",
            metadata={"mark_type": "OBSERVED_OPTION_MARK"},
        ))


def bridge(position, bid, ask):
    trade = OptionTradeBridgeInput(
        position=position, quantity=1, contract_multiplier=50,
        entry_underlying=100, exit_underlying=101, entry_delta=0.5, entry_gamma=0.02,
        entry_theta_per_day=-0.3, entry_vega_per_vol_point=0.08,
        entry_iv_percent=20, exit_iv_percent=19, elapsed_days=1,
        entry_bid=bid, entry_ask=bid + 0.2, exit_bid=ask, exit_ask=ask + 0.2, fees_inr=0,
    )
    return decompose_option_trade_pnl(trade)


def test_open_defined_risk_option_state_joins_premium_marks_and_theta_iv_bridges(tmp_path):
    db = DerivativesSubledger(tmp_path / "derivatives.sqlite")
    ledger = CanonicalPortfolioLedger(tmp_path / "canonical.sqlite")
    open_spread(db)
    import_and_mark(db, ledger)
    bridges = {
        CONTRACTS[0]: bridge("LONG", 10, 12),
        CONTRACTS[1]: bridge("SHORT", 4, 3),
    }

    result = assess_option_package_for_learning(
        package=db.snapshot("spread-1"), canonical_snapshot=ledger.snapshot("paper-1"),
        canonical_event_count=ledger.event_count(), expected_contract_ids=CONTRACTS,
        as_of=NOW, greek_bridges_by_contract=bridges,
    )

    assert result.lifecycle_status == "OPEN_DEFINED_RISK"
    assert result.defined_risk is True
    assert result.premium_cash_flow_inr == Decimal("-300")
    assert result.position_gross_pnl_inr == Decimal("150")
    assert result.theta_attribution_inr == pytest.approx(0.0)
    assert result.iv_attribution_inr == pytest.approx(0.0)
    assert result.learning_eligible is True
    assert result.broker_settlement_observed is False
    assert len(result.state_sha256) == 64
    db.close()


def test_expired_spread_requires_subledger_settlement_and_zero_canonical_positions(tmp_path):
    db = DerivativesSubledger(tmp_path / "derivatives.sqlite")
    ledger = CanonicalPortfolioLedger(tmp_path / "canonical.sqlite")
    open_spread(db)
    import_derivatives_package(db, ledger, "spread-1")
    expiry = date(2026, 12, 24)
    cutoff = datetime(2026, 12, 24, 15, 30, tzinfo=timezone.utc)
    published = cutoff + timedelta(minutes=2)
    for index, (contract_id, spot) in enumerate(zip(CONTRACTS, ("115", "115"), strict=True)):
        db.settle_expiry(
            package_id="spread-1", contract_id=contract_id, event_id=f"settle-{index}",
            settlement_date=expiry, expiry_cutoff_at=cutoff, expiry_calendar_sha256="c" * 64,
            settlement_at=published + timedelta(minutes=1), published_at=published,
            underlying_price=Decimal(spot), source_id="official-fixture-source", source_sha256="d" * 64,
        )
    import_derivatives_package(db, ledger, "spread-1")

    result = assess_option_package_for_learning(
        package=db.snapshot("spread-1"), canonical_snapshot=ledger.snapshot("paper-1"),
        canonical_event_count=ledger.event_count(), expected_contract_ids=CONTRACTS,
        as_of=published + timedelta(minutes=2),
    )

    assert result.lifecycle_status == "SETTLED"
    assert result.position_gross_pnl_inr == Decimal("200")
    assert result.learning_eligible is True
    assert result.mark_source == "CANONICAL_EXPIRY_SETTLEMENT"
    db.close()


def test_unhedged_package_and_stale_open_option_marks_are_ineligible(tmp_path):
    db = DerivativesSubledger(tmp_path / "derivatives.sqlite")
    ledger = CanonicalPortfolioLedger(tmp_path / "canonical.sqlite")
    open_spread(db, fill_short=False)
    import_derivatives_package(db, ledger, "spread-1")
    with pytest.raises(OptionsLifecycleLearningError, match="not learner-eligible"):
        assess_option_package_for_learning(
            package=db.snapshot("spread-1"),
            canonical_snapshot=ledger.snapshot("paper-1"), canonical_event_count=ledger.event_count(),
            expected_contract_ids=CONTRACTS, as_of=NOW,
        )
    db.close()


def test_stale_marks_subledger_quantity_drift_and_missing_greek_legs_fail_closed(tmp_path):
    db = DerivativesSubledger(tmp_path / "derivatives.sqlite")
    ledger = CanonicalPortfolioLedger(tmp_path / "canonical.sqlite")
    open_spread(db)
    import_and_mark(db, ledger)
    package = db.snapshot("spread-1")
    account = ledger.snapshot("paper-1")
    bridges = {CONTRACTS[0]: bridge("LONG", 10, 12), CONTRACTS[1]: bridge("SHORT", 4, 3)}

    stale = deepcopy(account)
    stale_row = next(row for row in stale["positions"] if row["instrument_id"] == CONTRACTS[0])
    stale_row["mark_at"] = (NOW - timedelta(minutes=2)).isoformat()
    with pytest.raises(OptionsLifecycleLearningError, match="stale"):
        assess_option_package_for_learning(
            package=package, canonical_snapshot=stale, canonical_event_count=ledger.event_count(),
            expected_contract_ids=CONTRACTS, as_of=NOW, greek_bridges_by_contract=bridges,
        )

    drifted = deepcopy(package)
    drifted["leg_filled_quantities"]["long"] = 49
    with pytest.raises(OptionsLifecycleLearningError, match="differs from verified subledger fills"):
        assess_option_package_for_learning(
            package=drifted, canonical_snapshot=account, canonical_event_count=ledger.event_count(),
            expected_contract_ids=CONTRACTS, as_of=NOW, greek_bridges_by_contract=bridges,
        )

    with pytest.raises(OptionsLifecycleLearningError, match="each open option leg"):
        assess_option_package_for_learning(
            package=package, canonical_snapshot=account, canonical_event_count=ledger.event_count(),
            expected_contract_ids=CONTRACTS, as_of=NOW,
            greek_bridges_by_contract={CONTRACTS[0]: bridges[CONTRACTS[0]]},
        )
    db.close()

