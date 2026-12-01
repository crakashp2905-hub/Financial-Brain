from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from financial_brain.execution.algos import Day, Order
from financial_brain.forward_edge.schedule_comparison import (
    ScheduleComparisonError,
    ScheduleSession,
    compare_twap_vwap_sessions,
)


def _session(day_offset: int = 0, *, qty: float = 300.0) -> ScheduleSession:
    n = 20
    close = np.linspace(100.0, 101.0, n)
    day = Day(
        m=np.arange(n), o=close.copy(), h=close + 0.2, l=close - 0.2, c=close.copy(),
        v=np.full(n, 100.0), curve=np.full(n, 1.0 / n), sigma_d=0.02, hs=0.0005,
    )
    return ScheduleSession(date(2025, 1, 1) + timedelta(days=day_offset), "NSE:RELIANCE", day,
                           Order(qty, 0, n - 1), 5.0, f"{day_offset + 1:064x}")


def test_twap_vwap_are_compared_on_same_arrival_market_and_cost_inputs() -> None:
    report = compare_twap_vwap_sessions(sessions=(_session(), _session(1)), seed=13)

    assert report["schema"] == "fb.matched-twap-vwap-comparison.v1"
    assert report["summary"]["paired_session_count"] == 2
    assert report["summary"]["winner_declared"] is False
    assert report["force_completion"] is False
    assert report["promotion_inference_allowed"] is False
    assert report["evidence_class"] == "SIMULATED_MINUTE_OHLCV_PROXY"
    for session in report["sessions"]:
        assert session["same_market_inputs"] is True
        assert session["twap"]["arrival_price"] == session["vwap"]["arrival_price"]
        assert session["twap"]["arrival_price"] == session["arrival_price"]
        assert session["twap"]["unfilled_orders_modeled"] is True
        assert session["vwap"]["unfilled_orders_modeled"] is True
    assert report["report_sha256"] == compare_twap_vwap_sessions(
        sessions=(_session(), _session(1)), seed=13)["report_sha256"]


def test_unfilled_orders_are_not_forced_to_complete() -> None:
    report = compare_twap_vwap_sessions(sessions=(_session(qty=5_000.0),))
    row = report["sessions"][0]
    assert row["twap"]["unfilled_ratio"] > 0
    assert row["vwap"]["unfilled_ratio"] > 0
    assert row["twap"]["forced_completion_ratio"] == 0
    assert row["vwap"]["forced_completion_ratio"] == 0


@pytest.mark.parametrize("sessions", [(), (_session(), _session())])
def test_empty_or_duplicate_session_cohort_fails_closed(sessions) -> None:
    with pytest.raises(ScheduleComparisonError):
        compare_twap_vwap_sessions(sessions=sessions)


def test_invalid_fee_or_source_hash_fails_closed() -> None:
    valid = _session()
    invalid_fee = ScheduleSession(valid.session, valid.instrument_id, valid.day,
                                  valid.order, -1.0, valid.source_sha256)
    invalid_hash = ScheduleSession(valid.session, valid.instrument_id, valid.day,
                                   valid.order, valid.fee_bp, "z" * 64)
    with pytest.raises(ScheduleComparisonError):
        compare_twap_vwap_sessions(sessions=(invalid_fee,))
    with pytest.raises(ScheduleComparisonError):
        compare_twap_vwap_sessions(sessions=(invalid_hash,))


def test_invalid_volume_curve_fails_closed() -> None:
    valid = _session()
    valid.day.curve[:] = 0
    with pytest.raises(ScheduleComparisonError):
        compare_twap_vwap_sessions(sessions=(valid,))
