from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.forward_edge.paper_accounting import rebuild_paper_accounting
from financial_brain.learning.differential import (
    DifferentialCheckpoint,
    DifferentialValidationError,
    verify_portfolio_transition_series,
)
from financial_brain.learning.pomdp import DataHealth, TradingObservation


NOW = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
CAPITAL = Decimal("100000")


def _learner_observation(index: int, *, cash: Decimal, holdings: dict[str, Decimal]) -> TradingObservation:
    at = NOW + timedelta(minutes=index)
    evidence = EvidenceRef(f"learner-state-{index}", "a" * 64, at, "paper-differential-test")
    return TradingObservation(
        observation_id=f"state-{index}", observed_at_utc=at,
        market_features={"nifty_return_5m": 0.0}, holdings=holdings, cash_inr=cash,
        drawdown_fraction=0.0, outstanding_orders=(), remaining_time_seconds=1000,
        data_health=DataHealth.HEALTHY, model_uncertainty={"return_std": 0.0}, evidence=(evidence,),
    )


def _canonical(*, with_fill: bool):
    events = ([{"event_id": "event-1", "instrument_id": "NSE:INFY"}]
              if with_fill else [])
    intents = ([{"order_id": "order-1", "event_id": "event-1", "side": "BUY", "quantity": 2,
                 "limit_price": "100", "simulated_at": NOW.isoformat()}]
               if with_fill else [])
    receipts = ([{"order_id": "order-1", "status": "FILLED", "filled_quantity": 2,
                  "average_price": "100", "charges_inr": "1.00",
                  "cost_items": [{"order_id": "order-1", "total": "1.00"}],
                  "simulation_fidelity": "TEST_FIXTURE"}]
                if with_fill else [])
    return rebuild_paper_accounting(account_id="differential", capital=CAPITAL,
                                    events=events, intents=intents, receipts=receipts)


def test_every_checkpoint_matches_rebuilt_oms_cash_positions_and_balanced_ledger():
    initial = _canonical(with_fill=False)
    after_buy = _canonical(with_fill=True)
    report = verify_portfolio_transition_series((
        DifferentialCheckpoint("before-fill", _learner_observation(0, cash=CAPITAL, holdings={}), initial),
        DifferentialCheckpoint("after-fill", _learner_observation(
            1, cash=Decimal("99799"), holdings={"NSE:INFY": Decimal("2")}), after_buy),
    ))

    assert report.verified is True
    assert report.checkpoint_count == 2
    assert report.observation_ids == ("state-0", "state-1")
    assert len(report.sha256) == 64


def test_differential_fails_on_cash_position_or_unreconciled_canonical_mismatch():
    canonical = _canonical(with_fill=True)
    wrong_cash = _learner_observation(1, cash=Decimal("99800"), holdings={"NSE:INFY": Decimal("2")})
    with pytest.raises(DifferentialValidationError, match="learner cash"):
        verify_portfolio_transition_series((DifferentialCheckpoint("bad-cash", wrong_cash, canonical),))
    wrong_position = _learner_observation(1, cash=Decimal("99799"), holdings={"NSE:INFY": Decimal("1")})
    with pytest.raises(DifferentialValidationError, match="learner positions"):
        verify_portfolio_transition_series((DifferentialCheckpoint("bad-position", wrong_position, canonical),))
    broken = {**canonical, "ledger_balanced": False}
    with pytest.raises(DifferentialValidationError, match="not reconciled"):
        verify_portfolio_transition_series((DifferentialCheckpoint("bad-ledger", wrong_position, broken),))


def test_differential_requires_ordered_portfolio_transition_checkpoints():
    first = DifferentialCheckpoint("first", _learner_observation(1, cash=CAPITAL, holdings={}),
                                   _canonical(with_fill=False))
    second = DifferentialCheckpoint("second", _learner_observation(1, cash=CAPITAL, holdings={}),
                                    _canonical(with_fill=False))
    with pytest.raises(DifferentialValidationError, match="advance in event time"):
        verify_portfolio_transition_series((first, second))
