from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.learning.action_mask import (
    ActionCandidate, ActionMaskContext, ActionMaskError, build_action_mask,
)


NOW = datetime(2026, 11, 30, 9, 30, tzinfo=timezone.utc)


def context(**changes):
    fields = {
        "now": NOW,
        "session_close": NOW + timedelta(hours=6),
        "contract_expiries": {"NIFTY-OPT": NOW + timedelta(hours=5)},
        "tradable_instruments": frozenset({"NIFTY-OPT", "INFY"}),
        "permitted_order_types": frozenset({"LIMIT", "MARKETABLE_LIMIT"}),
        "remaining_max_loss_inr": Decimal("10000"),
        "max_concentration_fraction": Decimal("0.3"),
        "context_sha256": "a" * 64,
    }
    fields.update(changes)
    return ActionMaskContext(**fields)


def candidate(action, instrument="NIFTY-OPT", order="LIMIT", loss="1000", concentration="0.2",
              seconds=60, expiry=True):
    return ActionCandidate(action, instrument, order, Decimal(loss), Decimal(concentration), seconds, expiry)


def test_action_mask_allows_only_tradable_supported_time_risk_and_order_candidates():
    rows = (
        ActionCandidate("CASH", None, None, Decimal(0), Decimal("0.1")),
        candidate("BUY_NIFTY", concentration="0.25"),
        candidate("BUY_INFY", instrument="INFY", order="MARKETABLE_LIMIT", expiry=False),
    )
    result = build_action_mask(rows, context=context())
    assert result.eligible_actions == ("CASH", "BUY_NIFTY", "BUY_INFY")
    assert result.fallback_only is False
    assert result.masked_reasons["BUY_NIFTY"] == ()
    assert len(result.mask_sha256) == 64


@pytest.mark.parametrize("candidate_row, context_row, reason", [
    (candidate("STALE", instrument="UNKNOWN"), context(), "INSTRUMENT_NOT_TRADABLE"),
    (candidate("BAD_ORDER", order="ICEBERG"), context(), "ORDER_TYPE_NOT_PERMITTED"),
    (candidate("TOO_LATE", seconds=6 * 60 * 60), context(), "INSUFFICIENT_REMAINING_TIME"),
    (candidate("TOO_RISKY", loss="10001"), context(), "MAX_LOSS_BUDGET_EXCEEDED"),
    (candidate("TOO_CONCENTRATED", concentration="0.31"), context(), "CONCENTRATION_LIMIT_EXCEEDED"),
    (candidate("NO_EXPIRY", instrument="UNKNOWN", expiry=True),
     context(tradable_instruments=frozenset({"UNKNOWN"}), contract_expiries={}), "CONTRACT_EXPIRY_MISSING"),
])
def test_disallowed_instrument_time_loss_concentration_and_order_type_are_masked(
    candidate_row, context_row, reason,
):
    result = build_action_mask((ActionCandidate("CASH", None, None, Decimal(0), Decimal(0)),
                                candidate_row), context=context_row)
    assert result.eligible_actions == ("CASH",)
    assert reason in result.masked_reasons[candidate_row.action_id]
    assert result.fallback_only is True


def test_mask_requires_cash_fallback_unique_actions_and_context_hash():
    cash = ActionCandidate("CASH", None, None, Decimal(0), Decimal(0))
    with pytest.raises(ActionMaskError, match="including the CASH"):
        build_action_mask((candidate("BUY"),), context=context())
    with pytest.raises(ActionMaskError, match="unique"):
        build_action_mask((cash, cash), context=context())
    with pytest.raises(ActionMaskError, match="context SHA-256"):
        context(context_sha256="bad")

