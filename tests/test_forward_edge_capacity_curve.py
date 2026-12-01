from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from financial_brain.forward_edge.capacity_curve import (
    CapacityCurveError,
    CapacityCurveObservation,
    build_capacity_curve_with_intervals,
)


def _observations(*, evidence_class: str = "FIXTURE") -> tuple[CapacityCurveObservation, ...]:
    first = date(2025, 1, 1)
    rows = []
    for level, notional in (("small", 10_000.0), ("large", 20_000.0)):
        for index in range(30):
            no_fill = level == "large" and index == 4
            rows.append(CapacityCurveObservation(
                capacity_level_id=level,
                target_notional_inr=notional,
                session=first + timedelta(days=index),
                capital_base_inr=100_000.0,
                deployed_capital_inr=0.0 if no_fill else notional,
                market_participation=0.0 if no_fill else notional / 1_000_000.0,
                gross_pnl_inr=0.0 if no_fill else (index % 5 - 1) * 120.0,
                execution_cost_inr=0.0 if no_fill else 12.0,
                source_sha256=f"{index + (0 if level == 'small' else 100):064x}",
                evidence_class=evidence_class,
            ))
    return tuple(rows)


def test_matched_capacity_curve_has_reproducible_pointwise_bands_and_keeps_no_fill() -> None:
    observations = _observations()
    report = build_capacity_curve_with_intervals(observations=observations, resamples=300)
    repeated = build_capacity_curve_with_intervals(observations=observations, resamples=300)

    assert report == repeated
    assert report["report_sha256"]
    assert report["promotion_inference_allowed"] is False
    assert report["matched_sessions"] == [row.session.isoformat() for row in observations[:30]]
    small, large = report["points"]
    assert small["target_notional_inr"] == 10_000.0
    assert large["target_notional_inr"] == 20_000.0
    assert large["no_fill_session_count"] == 1
    assert large["session_count"] == 30
    assert large["confidence_interval"]["pointwise"] is True
    assert large["confidence_interval"]["method"] == "STATIONARY_BLOCK_PERCENTILE_CI"
    assert large["calibrated_from_observed_evidence"] is False
    assert large["confidence_interval"]["lower"] <= large["mean_net_return_on_capital"]
    assert large["mean_net_return_on_capital"] <= large["confidence_interval"]["upper"]


@pytest.mark.parametrize("mutate", [
    lambda rows: rows + (replace(rows[-1], session=rows[-1].session),),
    lambda rows: rows[:-1],
    lambda rows: rows[:-1] + (replace(rows[-1], source_sha256="x" * 64),),
    lambda rows: rows[:-1] + (replace(rows[-1], execution_cost_inr=-1.0),),
    lambda rows: rows[:-1] + (replace(rows[-1], target_notional_inr=21_000.0),),
    lambda rows: rows[:-1] + (replace(rows[-1], session=datetime(2025, 2, 1)),),
    lambda rows: rows[:-1] + (replace(rows[-1], market_participation=1.01),),
    lambda rows: rows[:34] + (replace(rows[34], gross_pnl_inr=1.0),) + rows[35:],
])
def test_invalid_or_unmatched_capacity_evidence_fails_closed(mutate) -> None:
    with pytest.raises(CapacityCurveError):
        build_capacity_curve_with_intervals(observations=mutate(_observations()))


def test_too_few_sessions_fails_closed() -> None:
    rows = _observations()
    insufficient = tuple(row for row in rows if row.session < date(2025, 1, 11))
    with pytest.raises(CapacityCurveError, match="sessions"):
        build_capacity_curve_with_intervals(observations=insufficient, minimum_sessions=20)


def test_only_observed_or_reconciled_rows_can_set_observed_calibration_flag() -> None:
    rows = _observations(evidence_class="LIVE_OBSERVED")
    report = build_capacity_curve_with_intervals(observations=rows, resamples=200)
    assert all(point["calibrated_from_observed_evidence"] for point in report["points"])

    mixed = rows[:-1] + (replace(rows[-1], evidence_class="FIXTURE"),)
    report = build_capacity_curve_with_intervals(observations=mixed, resamples=200)
    assert report["points"][-1]["calibrated_from_observed_evidence"] is False
