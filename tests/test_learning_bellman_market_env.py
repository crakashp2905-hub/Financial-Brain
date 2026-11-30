from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.learning.bellman import Transition, fitted_q_iteration
from financial_brain.learning.discrete_trading_env import (
    DiscreteAction,
    DiscreteMarketQuote,
    DiscretePaperEnvironment,
    DiscreteTradingConfig,
)


START = datetime(2026, 11, 30, 4, 15, tzinfo=timezone.utc)


def quote(index, *, price):
    timestamp = START + timedelta(seconds=index)
    return DiscreteMarketQuote(
        "NSE:INFY", Decimal(str(price - 0.05)), Decimal(str(price + 0.05)),
        timestamp, timestamp, timestamp, "hand-derived-market-fixture",
        f"{index + 1:064x}",
    )


def environment():
    return DiscretePaperEnvironment(
        instrument_id="NSE:INFY",
        config=DiscreteTradingConfig(
            initial_cash=Decimal("10000"), maximum_position_fraction=Decimal("0.5"),
            maximum_quote_age_seconds=2, commission_bps=Decimal("1"),
            tax_bps=Decimal("0.5"), slippage_bps=Decimal("0.5"),
        ),
        initial_mark=Decimal("100"),
    )


def test_two_step_market_quote_rewards_feed_terminal_bellman_backup():
    book = environment()
    enter = book.step(DiscreteAction.ENTER, quote(0, price=100),
                      decision_at=START)
    exit_result = book.step(DiscreteAction.EXIT, quote(1, price=101),
                            decision_at=START + timedelta(seconds=1))
    transitions = (
        Transition("FLAT_100", "ENTER", float(enter.reward_bps), "LONG_101", False),
        Transition("LONG_101", "EXIT", float(exit_result.reward_bps), None, True),
    )
    q = fitted_q_iteration(transitions, gamma=0.5, iterations=2)
    assert q[("LONG_101", "EXIT")] == pytest.approx(float(exit_result.reward_bps))
    assert q[("FLAT_100", "ENTER")] == pytest.approx(
        float(enter.reward_bps) + 0.5 * float(exit_result.reward_bps),
    )
    assert exit_result.transaction_costs > 0
    assert enter.receipt_sha256 != exit_result.receipt_sha256


def test_three_step_market_quote_rewards_bootstrap_through_hold_and_terminal_exit():
    book = environment()
    enter = book.step(DiscreteAction.ENTER, quote(0, price=100),
                      decision_at=START)
    hold = book.step(DiscreteAction.HOLD, quote(1, price=101),
                     decision_at=START + timedelta(seconds=1))
    exit_result = book.step(DiscreteAction.EXIT, quote(2, price=102),
                            decision_at=START + timedelta(seconds=2))
    transitions = (
        Transition("FLAT_100", "ENTER", float(enter.reward_bps), "LONG_101", False),
        Transition("LONG_101", "HOLD", float(hold.reward_bps), "LONG_102", False),
        Transition("LONG_102", "EXIT", float(exit_result.reward_bps), None, True),
    )
    q = fitted_q_iteration(transitions, gamma=0.5, iterations=3)
    assert q[("LONG_102", "EXIT")] == pytest.approx(float(exit_result.reward_bps))
    assert q[("LONG_101", "HOLD")] == pytest.approx(
        float(hold.reward_bps) + 0.5 * float(exit_result.reward_bps),
    )
    assert q[("FLAT_100", "ENTER")] == pytest.approx(
        float(enter.reward_bps) + 0.5 * q[("LONG_101", "HOLD")],
    )
    assert exit_result.after.quantity == 0
    assert all(result.receipt_sha256 for result in (enter, hold, exit_result))

