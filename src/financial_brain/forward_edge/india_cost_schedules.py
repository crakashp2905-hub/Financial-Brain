"""Source-pinned effective-dated NSE/Zerodha retail cost schedule snapshots."""
from __future__ import annotations

from datetime import date

from financial_brain.costs.india import CostModel, Segment
from financial_brain.forward_edge.cost_schedule import CostSchedule, CostScheduleBook


SOURCE_REF = "docs/edge-program/sources/india-cost-schedule-sources-2026-11-30.md"
SOURCE_SHA256 = "31b54cd00053eb264e5305ef0c734c462ca62c106212911d7bf7edfaf9766b4e"
SCHEDULE_ID = "zerodha-nse-retail"
_FIRST_SUPPORTED = date(2023, 3, 24)
_EXCHANGE_REVISION = date(2026, 3, 1)
_STT_REVISION = date(2026, 4, 1)


def india_cost_schedules() -> CostScheduleBook:
    """Build immutable segment schedules from the reviewed source snapshot.

    The schedule book covers retail NSE equity delivery/intraday and equity futures/options.
    The model records exchange transaction charge plus NSE IPFT as one fee component,
    matching the aggregate per-crore outflow. It does not represent exercised-option STT.
    """
    schedules: list[CostSchedule] = []
    periods = (
        ("2023-03-24", _FIRST_SUPPORTED, date(2026, 2, 28), "pre-2026-03-01"),
        ("2026-03-01", _EXCHANGE_REVISION, date(2026, 3, 31), "2026-03-01"),
        ("2026-04-01", _STT_REVISION, None, "2026-04-01"),
    )
    for version, start, end, _label in periods:
        current_stt = start >= _STT_REVISION
        for segment in Segment:
            model = CostModel(
                stt_futures_sell=0.0005 if current_stt else 0.0002,
                stt_options_sell=0.0015 if current_stt else 0.001,
            )
            schedules.append(CostSchedule(
                schedule_id=SCHEDULE_ID,
                version=f"{version}-{segment.value}",
                effective_from=start,
                effective_to=end,
                segment=segment,
                model=model,
                source_ref=SOURCE_REF,
                source_sha256=SOURCE_SHA256,
            ))
    return CostScheduleBook(tuple(schedules))


__all__ = ["SCHEDULE_ID", "SOURCE_REF", "SOURCE_SHA256", "india_cost_schedules"]
