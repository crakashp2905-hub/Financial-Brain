from datetime import date

import pytest

from financial_brain.costs.india import Segment, Side
from financial_brain.forward_edge.cost_schedule import CostScheduleError
from financial_brain.forward_edge.india_cost_schedules import (
    SCHEDULE_ID,
    SOURCE_SHA256,
    india_cost_schedules,
)


def test_schedule_book_covers_all_nse_cash_and_equity_derivative_segments():
    book = india_cost_schedules()
    for segment in Segment:
        for day in (date(2023, 3, 24), date(2026, 2, 28), date(2026, 3, 1),
                    date(2026, 3, 31), date(2026, 4, 1), date(2026, 11, 30)):
            schedule = book.resolve(schedule_id=SCHEDULE_ID, segment=segment, day=day)
            assert schedule.source_sha256 == SOURCE_SHA256
            assert schedule.effective_from <= day
            assert schedule.effective_to is None or day <= schedule.effective_to


def test_effective_derivative_stt_changes_at_2026_04_01():
    book = india_cost_schedules()
    old_futures = book.resolve(schedule_id=SCHEDULE_ID, segment=Segment.FUT,
                               day=date(2026, 3, 31))
    new_futures = book.resolve(schedule_id=SCHEDULE_ID, segment=Segment.FUT,
                               day=date(2026, 4, 1))
    old_options = book.resolve(schedule_id=SCHEDULE_ID, segment=Segment.OPT,
                               day=date(2026, 3, 31))
    new_options = book.resolve(schedule_id=SCHEDULE_ID, segment=Segment.OPT,
                               day=date(2026, 4, 1))
    assert old_futures.one_way(day=date(2026, 3, 31), turnover=1_000_000,
                               side=Side.SELL, bucket="large")["stt"] == 200
    assert new_futures.one_way(day=date(2026, 4, 1), turnover=1_000_000,
                               side=Side.SELL, bucket="large")["stt"] == 500
    assert old_options.one_way(day=date(2026, 3, 31), turnover=1_000_000,
                               side=Side.SELL, bucket="large")["stt"] == 1000
    assert new_options.one_way(day=date(2026, 4, 1), turnover=1_000_000,
                               side=Side.SELL, bucket="large")["stt"] == 1500


def test_current_schedule_uses_verified_zerodha_transaction_fees_and_brokerage():
    book = india_cost_schedules()
    futures = book.resolve(schedule_id=SCHEDULE_ID, segment=Segment.FUT,
                           day=date(2026, 11, 30))
    options = book.resolve(schedule_id=SCHEDULE_ID, segment=Segment.OPT,
                           day=date(2026, 11, 30))
    cash = book.resolve(schedule_id=SCHEDULE_ID, segment=Segment.DELIVERY,
                        day=date(2026, 11, 30))
    assert futures.one_way(day=date(2026, 11, 30), turnover=1_000_000,
                           side=Side.BUY, bucket="large")["exchange"] == 18.3
    option_buy = options.one_way(day=date(2026, 11, 30), turnover=1_000_000,
                                 side=Side.BUY, bucket="large")
    assert option_buy["exchange"] == 355.3
    assert option_buy["brokerage"] == 20
    assert option_buy["stamp"] == 30
    assert cash.one_way(day=date(2026, 11, 30), turnover=1_000_000,
                        side=Side.BUY, bucket="large")["exchange"] == 30.7


def test_schedule_fails_closed_before_source_coverage_start():
    with pytest.raises(CostScheduleError, match="no unique"):
        india_cost_schedules().resolve(schedule_id=SCHEDULE_ID, segment=Segment.OPT,
                                       day=date(2023, 3, 23))
