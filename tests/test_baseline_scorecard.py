from datetime import date, timedelta
from decimal import Decimal

import pytest

from financial_brain.evaluation.baseline_scorecard import (
    BaselineScorecardError, DailyBaselineMetrics, build_baseline_scorecard,
)


def rows():
    start = date(2026, 1, 1)
    result = []
    for index in range(20):
        net = Decimal(100) if index == 0 else Decimal(-500) if index == 1 else Decimal(0)
        cost = Decimal(2)
        result.append(DailyBaselineMetrics(
            (start + timedelta(days=index)).isoformat(), net + cost, cost, net,
            Decimal("0.1"), index < 10, {"market": 0.8, "value": -0.2},
        ))
    return tuple(result)


def test_baseline_scorecard_reports_all_requested_metrics_separately():
    score = build_baseline_scorecard("fixed-v1", rows(), source_sha256="a" * 64)
    assert score.sessions == 20
    assert score.annualized_turnover == Decimal("25.2")
    assert score.cumulative_cost_drag_bps == Decimal(40)
    assert score.annualized_cost_drag_bps == Decimal(504)
    assert score.max_drawdown_fraction == Decimal("0.05")
    assert score.downside_cvar_5_bps == Decimal(-500)
    assert score.time_invested_fraction == Decimal("0.5")
    assert score.mean_factor_exposures == {"market": pytest.approx(0.8),
                                          "value": pytest.approx(-0.2)}
    assert len(score.report_sha256) == 64


def test_scorecard_rejects_gross_cost_net_and_factor_coverage_mismatches():
    with pytest.raises(BaselineScorecardError, match="gross return less measured"):
        DailyBaselineMetrics("2026-01-01", Decimal(10), Decimal(2), Decimal(9),
                             Decimal("0.1"), True, {"market": 0.8})
    altered = list(rows())
    row = altered[-1]
    altered[-1] = DailyBaselineMetrics(
        row.session, row.gross_return_bps, row.cost_bps, row.net_return_bps,
        row.turnover_fraction, row.invested, {"market": 0.8},
    )
    with pytest.raises(BaselineScorecardError, match="factor exposure coverage"):
        build_baseline_scorecard("fixed-v1", tuple(altered), source_sha256="a" * 64)


def test_scorecard_requires_unique_ordered_dates_and_minimum_tail_sample():
    with pytest.raises(BaselineScorecardError, match="20 dated"):
        build_baseline_scorecard("fixed-v1", rows()[:19], source_sha256="a" * 64)
    with pytest.raises(BaselineScorecardError, match="unique and chronological"):
        build_baseline_scorecard("fixed-v1", (rows()[0], rows()[0], *rows()[2:]),
                                 source_sha256="a" * 64)
