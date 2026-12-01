from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.learning.episode_liquidation import (
    CloseStatus,
    EpisodeLiquidationError,
    EpisodePosition,
    resolve_episode_liquidation,
)


CLOSE = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)


def quote(event_id, instrument, *, at=CLOSE, bid=100, ask=101, bid_size=10, ask_size=10):
    return MarketEvent(event_id, EventKind.QUOTE, "NSE", instrument, at, at, at,
                       {"bid": bid, "ask": ask, "bid_quantity": bid_size,
                        "ask_quantity": ask_size, "volume": 100},
                       "KITE_CONNECT_READ_ONLY", evidence_id="a" * 64)


def test_uses_bid_for_long_ask_for_short_and_marks_simulated_not_observed_fills():
    result = resolve_episode_liquidation(
        episode_id="ep-1", close_time_utc=CLOSE,
        positions=(
            EpisodePosition("NSE:INFY", Decimal("2"), quote("q1", "NSE:INFY"), True),
            EpisodePosition("NSE:TCS", Decimal("-1"), quote("q2", "NSE:TCS"), True),
        ),
    )
    assert result.positions[0].exit_side == "BID"
    assert result.positions[0].signed_exit_value == Decimal("200")
    assert result.positions[1].exit_side == "ASK"
    assert result.positions[1].signed_exit_value == Decimal("-101")
    assert result.quoted_exit_value == Decimal("99")
    assert result.reward_eligible is True
    assert result.broker_fill_observed is False


def test_displayed_depth_caps_quantity_and_leaves_residual_unresolved():
    result = resolve_episode_liquidation(
        episode_id="ep-2", close_time_utc=CLOSE,
        positions=(EpisodePosition("NSE:INFY", Decimal("15"),
                                   quote("q", "NSE:INFY", bid_size=7), True),),
    )
    row = result.positions[0]
    assert row.status is CloseStatus.QUOTED_PARTIAL_EXIT
    assert row.quoted_exit_quantity == Decimal("7")
    assert row.unresolved_quantity == Decimal("8")
    assert result.reward_eligible is False


@pytest.mark.parametrize("position, message", [
    (EpisodePosition("NSE:INFY", Decimal("1"), None, True), "missing, mismatched"),
    (EpisodePosition("NSE:INFY", Decimal("1"),
                     quote("old", "NSE:INFY", at=CLOSE - timedelta(minutes=2)), True),
     "missing, mismatched"),
    (EpisodePosition("NSE:INFY", Decimal("1"), quote("unsettled", "NSE:INFY"), False),
     "settlement/assignment"),
])
def test_unknown_marks_or_unsettled_positions_block_reward(position, message):
    result = resolve_episode_liquidation(episode_id="ep", close_time_utc=CLOSE,
                                         positions=(position,))
    assert result.reward_eligible is False
    assert result.positions[0].reason is not None
    assert message in result.positions[0].reason


def test_missing_quote_depth_duplicate_position_and_naive_close_fail():
    no_depth = MarketEvent("no-depth", EventKind.QUOTE, "NSE", "NSE:INFY", CLOSE,
                           CLOSE, CLOSE, {"bid": 100, "ask": 101},
                           "KITE_CONNECT_READ_ONLY", evidence_id="a" * 64)
    no_depth_position = EpisodePosition("NSE:INFY", Decimal("1"), no_depth, True)
    unknown = resolve_episode_liquidation(episode_id="ep", close_time_utc=CLOSE,
                                          positions=(no_depth_position,))
    assert unknown.positions[0].status is CloseStatus.UNKNOWN_MARK
    assert unknown.reward_eligible is False
    position = EpisodePosition("NSE:INFY", Decimal("1"), quote("q", "NSE:INFY"), True)
    with pytest.raises(EpisodeLiquidationError, match="unique instrument"):
        resolve_episode_liquidation(episode_id="ep", close_time_utc=CLOSE,
                                    positions=(position, position))
    with pytest.raises(EpisodeLiquidationError, match="timezone-aware"):
        resolve_episode_liquidation(episode_id="ep", close_time_utc=datetime(2026, 11, 30),
                                    positions=(position,))
