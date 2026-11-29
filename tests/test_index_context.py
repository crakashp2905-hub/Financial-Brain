from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from financial_brain.features.index_context import (
    ConstituentReturn,
    ConstituentSnapshot,
    IndexContextError,
    build_index_context,
)
from financial_brain.forecasting.index_market import BAR, IndexBar15m


IST = ZoneInfo("Asia/Kolkata")
START = datetime(2026, 11, 25, 9, 30, tzinfo=IST)
SOURCE_SHA = "a" * 64


def bars(values, *, omit=(), delayed=()):
    result = []
    for offset, close in enumerate(values):
        end = START + BAR * offset
        if offset in omit:
            continue
        available = end + timedelta(seconds=2)
        if offset in delayed:
            available += timedelta(minutes=2)
        result.append(IndexBar15m(end - BAR, end, available, close, close, close, close))
    return result


def constituent(symbol, ret, weight, end):
    return ConstituentReturn(symbol, ret, end, end + timedelta(seconds=2), "KITE_BARS",
                             SOURCE_SHA, weight, end, end + timedelta(seconds=3), SOURCE_SHA)


def snapshot(end, rows, expected=3):
    return ConstituentSnapshot("NIFTY", end, end.date(), end + timedelta(seconds=4),
                               "NSE_MEMBERSHIP", SOURCE_SHA, expected, tuple(rows))


def test_aligned_index_context_has_nifty_bank_correlation_sector_rs_and_weighted_breadth():
    target = bars([100, 101, 100, 102, 103])
    bank = bars([200, 202, 200, 204, 206])
    sector = bars([300, 300, 303, 306, 309])
    end = target[-1].end
    members = [constituent("A", .02, .5, end), constituent("B", -.01, .3, end),
               constituent("C", .00, .2, end)]
    result = build_index_context({"NIFTY": target, "BANKNIFTY": bank, "NIFTY_IT": sector},
                                 target_index="NIFTY", bank_index="BANKNIFTY",
                                 sector_indices=["NIFTY_IT"],
                                 decision_at=end + timedelta(seconds=10), lookback=20,
                                 constituents=snapshot(end, members))
    assert result["target_return_15m"] == pytest.approx(103 / 102 - 1)
    assert result["bank_relative_return_15m"] == pytest.approx(0)
    assert result["target_bank_correlation_15m"] == pytest.approx(1)
    assert result["correlation_observations"] == 4
    assert result["sector_relative_returns_15m"]["NIFTY_IT"] == pytest.approx(0)
    breadth = result["constituent_breadth"]
    assert breadth["status"] == "AVAILABLE"
    assert breadth["advancers_fraction"] == pytest.approx(1 / 3)
    assert breadth["weight_status"] == "COMPLETE"
    assert breadth["weight_hhi"] == pytest.approx(.38)
    assert breadth["top_5_weight_fraction"] == pytest.approx(1)
    assert breadth["weighted_advancers_fraction"] == pytest.approx(.5)


def test_index_context_never_forward_fills_or_accepts_unavailable_bars():
    end = START + 4 * BAR
    with pytest.raises(IndexContextError, match="latest bars"):
        build_index_context({"NIFTY": bars([100, 101, 100, 102, 103]),
                             "BANKNIFTY": bars([200, 202, 200, 204, 206], omit=(4,))},
                            target_index="NIFTY", bank_index="BANKNIFTY", sector_indices=[],
                            decision_at=end + timedelta(seconds=10))
    # Both feeds have the same latest clock, but the delayed target bar is not yet known.
    with pytest.raises(IndexContextError, match="latest bars"):
        build_index_context({"NIFTY": bars([100, 101, 100, 102, 103], delayed=(4,)),
                             "BANKNIFTY": bars([200, 202, 200, 204, 206])},
                            target_index="NIFTY", bank_index="BANKNIFTY", sector_indices=[],
                            decision_at=end + timedelta(seconds=10))


def test_breadth_works_without_weights_but_concentration_stays_unavailable():
    end = START + 2 * BAR
    members = [replace(constituent("A", .01, .4, end), weight_fraction=None,
                       weight_observed_at=None, weight_available_at=None, weight_source_sha256=None),
               replace(constituent("B", -.01, .4, end), weight_fraction=None,
                       weight_observed_at=None, weight_available_at=None, weight_source_sha256=None)]
    result = build_index_context({"NIFTY": bars([100, 101, 102]),
                                  "BANKNIFTY": bars([200, 202, 204])},
                                 target_index="NIFTY", bank_index="BANKNIFTY", sector_indices=[],
                                 decision_at=end + timedelta(seconds=10),
                                 constituents=snapshot(end, members, expected=2))
    metrics = result["constituent_breadth"]
    assert metrics["advancers_fraction"] == pytest.approx(.5)
    assert metrics["weight_hhi"] is None
    assert metrics["weight_status"] == "UNAVAILABLE"


def test_constituent_weight_future_data_or_low_coverage_fails_closed():
    end = START + 2 * BAR
    future_weight = replace(constituent("A", .01, .5, end),
                             weight_available_at=end + timedelta(minutes=1))
    other = [constituent("B", -.01, .3, end), constituent("C", .02, .2, end)]
    with pytest.raises(IndexContextError, match="weight is unavailable"):
        build_index_context({"NIFTY": bars([100, 101, 102]),
                             "BANKNIFTY": bars([200, 202, 204])},
                            target_index="NIFTY", bank_index="BANKNIFTY", sector_indices=[],
                            decision_at=end + timedelta(seconds=10),
                            constituents=snapshot(end, [future_weight, *other]))

    low = build_index_context({"NIFTY": bars([100, 101, 102]),
                               "BANKNIFTY": bars([200, 202, 204])},
                              target_index="NIFTY", bank_index="BANKNIFTY", sector_indices=[],
                              decision_at=end + timedelta(seconds=10),
                              constituents=snapshot(end, [constituent("A", .01, .5, end)], expected=4))
    assert low["constituent_breadth"]["status"] == "LOW_COVERAGE"
    assert low["constituent_breadth"]["advancers_fraction"] is None


def test_cross_index_context_rejects_stale_aligned_bars():
    end = START + 2 * BAR
    with pytest.raises(IndexContextError, match="stale"):
        build_index_context({"NIFTY": bars([100, 101, 102]),
                             "BANKNIFTY": bars([200, 202, 204])},
                            target_index="NIFTY", bank_index="BANKNIFTY", sector_indices=[],
                            decision_at=end + timedelta(minutes=30))


def test_index_context_requires_timezone_and_current_session_alignment():
    with pytest.raises(IndexContextError, match="timezone-aware"):
        build_index_context({"NIFTY": bars([100, 101, 102]),
                             "BANKNIFTY": bars([200, 202, 204])},
                            target_index="NIFTY", bank_index="BANKNIFTY", sector_indices=[],
                            decision_at=datetime(2026, 11, 25, 4, 45))

