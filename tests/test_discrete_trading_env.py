from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.learning.discrete_trading_env import (
    DiscreteAction,
    DiscreteMarketQuote,
    DiscretePaperEnvironment,
    DiscreteTradingConfig,
    DiscreteTradingError,
)


NOW = datetime(2026, 11, 30, 4, 15, tzinfo=timezone.utc)


def config(**changes):
    values = {
        "initial_cash": Decimal("10000"), "lot_size": 1, "maximum_quantity": 10,
        "maximum_position_fraction": Decimal("0.5"), "maximum_quote_age_seconds": 2,
        "commission_bps": Decimal("2"), "tax_bps": Decimal("1"),
        "slippage_bps": Decimal("1"),
    }
    values.update(changes)
    return DiscreteTradingConfig(**values)


def quote(*, bid="99.90", ask="100.10", age=0, instrument="NSE:INFY"):
    received = NOW - timedelta(seconds=age)
    return DiscreteMarketQuote(
        instrument, Decimal(bid), Decimal(ask), received - timedelta(milliseconds=10),
        received, received, "kite-paper-quotes", "a" * 64,
    )


def env(**changes):
    return DiscretePaperEnvironment(instrument_id="NSE:INFY", config=config(**changes),
                                    initial_mark=Decimal("100"))


def test_discrete_actions_change_only_feasible_inventory_and_account_exactly():
    book = env()
    q = quote()
    assert book.feasible_actions(q, decision_at=NOW) == (
        DiscreteAction.HOLD, DiscreteAction.CASH, DiscreteAction.ENTER,
    )
    enter = book.step(DiscreteAction.ENTER, q, decision_at=NOW)
    assert enter.after.quantity == 1
    assert enter.after.cash < Decimal("9900")
    assert enter.transaction_costs > Decimal("0.10")  # spread + slippage + commission/tax
    assert enter.gross_pnl - enter.transaction_costs == enter.net_pnl
    assert enter.action in enter.feasible_actions
    assert DiscreteAction.REDUCE not in book.feasible_actions(q, decision_at=NOW)
    with pytest.raises(DiscreteTradingError, match="feasible support"):
        book.step(DiscreteAction.REDUCE, q, decision_at=NOW)
    exit_result = book.step(DiscreteAction.EXIT, q, decision_at=NOW)
    assert exit_result.after.quantity == 0
    assert exit_result.after.cash < Decimal("10000")  # round trip pays spread and costs
    assert DiscreteAction.CASH in book.feasible_actions(q, decision_at=NOW)


def test_reduce_requires_more_than_one_lot_and_reduces_one_fixed_lot():
    book = env(lot_size=2, maximum_quantity=8)
    q = quote()
    book.step(DiscreteAction.ENTER, q, decision_at=NOW)
    assert book.state.quantity == 2
    assert DiscreteAction.REDUCE not in book.feasible_actions(q, decision_at=NOW)
    book.step(DiscreteAction.ENTER, q, decision_at=NOW)
    assert book.state.quantity == 4
    result = book.step(DiscreteAction.REDUCE, q, decision_at=NOW)
    assert result.fill_quantity == 2
    assert result.after.quantity == 2


def test_cash_is_an_explicit_flat_state_action_and_cash_limits_gate_entry():
    book = env(maximum_position_fraction=Decimal("0.005"))
    q = quote()
    assert book.feasible_actions(q, decision_at=NOW) == (DiscreteAction.HOLD, DiscreteAction.CASH)
    result = book.step(DiscreteAction.CASH, q, decision_at=NOW)
    assert result.fill_quantity == 0
    assert result.after.cash == result.before.cash
    assert result.net_pnl == 0
    with pytest.raises(DiscreteTradingError, match="feasible support"):
        book.step(DiscreteAction.ENTER, q, decision_at=NOW)


def test_stale_future_wrong_instrument_and_uncrossed_quote_fail_closed():
    book = env()
    with pytest.raises(DiscreteTradingError, match="stale"):
        book.feasible_actions(quote(age=3), decision_at=NOW)
    with pytest.raises(DiscreteTradingError, match="future-dated"):
        book.feasible_actions(quote(age=-1), decision_at=NOW)
    with pytest.raises(DiscreteTradingError, match="instrument"):
        book.feasible_actions(quote(instrument="NSE:RELIANCE"), decision_at=NOW)
    with pytest.raises(DiscreteTradingError, match="non-crossed"):
        quote(bid="100.20", ask="100.10")


def test_entry_size_and_quote_clock_contract_are_validated():
    with pytest.raises(DiscreteTradingError, match="positive initial cash"):
        config(initial_cash=Decimal("0"))
    with pytest.raises(DiscreteTradingError, match="exchange, receipt"):
        DiscreteMarketQuote("NSE:INFY", Decimal("100"), Decimal("101"), NOW + timedelta(seconds=1),
                            NOW, NOW, "kite", "b" * 64)

