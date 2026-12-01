from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from financial_brain.costs.india import CostModel, Segment, Side
from financial_brain.forward_edge.cost_schedule import CostSchedule, CostScheduleBook
from financial_brain.forward_edge.instrument_cost_rules import (
    InstrumentCategory,
    InstrumentCostRule,
    InstrumentCostRuleBook,
    InstrumentCostRuleError,
)


DAY = date(2026, 11, 27)
DECISION = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
HASH = "a" * 64


def schedule(schedule_id="delivery-costs", effective_from=DAY, effective_to=None):
    return CostSchedule(schedule_id, f"v-{effective_from.isoformat()}", effective_from,
                        effective_to, Segment.DELIVERY, CostModel(), "local-fee-schedule", HASH)


def rule(effective_from=DAY, effective_to=None, *, participation=0.1):
    return InstrumentCostRule(
        InstrumentCategory.CASH_EQUITY, effective_from, effective_to, Segment.DELIVERY,
        "delivery-costs", "large", participation, "NSE-category-rules", HASH)


def assess(book=None, *, quantity=100, volume=1000, available=DECISION):
    costs = CostScheduleBook((schedule(),))
    rules = book or InstrumentCostRuleBook((rule(),))
    return rules.assess_order(
        instrument_id="NSE:INFY", category=InstrumentCategory.CASH_EQUITY, trade_date=DAY,
        quantity=quantity, turnover_inr=15000, side=Side.BUY,
        volume_session_date=DAY, volume_available_at=available, decision_at=DECISION,
        observed_volume=volume, volume_evidence_sha256=HASH, schedules=costs)


def test_instrument_category_resolves_effective_cost_components_and_participation():
    result = assess()
    assert result.participation_fraction == 0.1
    assert result.category is InstrumentCategory.CASH_EQUITY
    assert result.fee_components["segment"] == "delivery"
    assert result.fee_components["schedule_id"] == "delivery-costs"
    assert result.fee_components["impact"] > 0
    assert len(result.category_rule_sha256) == len(result.schedule_sha256) == 64
    with pytest.raises(TypeError):
        result.fee_components["total"] = 0


def test_rule_and_fee_schedule_versions_are_selected_by_trade_date():
    prior_day = date(2026, 11, 26)
    next_day = date(2026, 11, 28)
    costs = CostScheduleBook((
        schedule(effective_from=prior_day, effective_to=DAY),
        schedule(effective_from=next_day),
    ))
    rules = InstrumentCostRuleBook((
        rule(effective_from=prior_day, effective_to=DAY, participation=0.1),
        rule(effective_from=next_day, participation=0.05),
    ))
    selected = costs.resolve(schedule_id="delivery-costs", segment=Segment.DELIVERY, day=DAY)
    assert selected.version == "v-2026-11-26"
    result = rules.resolve(category=InstrumentCategory.CASH_EQUITY, day=DAY)
    assert result.maximum_participation_fraction == 0.1


def test_cost_resolution_fails_closed_for_future_volume_or_excess_participation():
    with pytest.raises(InstrumentCostRuleError, match="available by decision"):
        assess(available=DECISION.replace(hour=11))
    with pytest.raises(InstrumentCostRuleError, match="participation cap"):
        assess(quantity=101, volume=1000)


def test_cost_category_segment_mismatch_and_overlapping_rules_are_rejected():
    with pytest.raises(InstrumentCostRuleError, match="incompatible"):
        InstrumentCostRule(InstrumentCategory.INDEX_OPTION, DAY, None, Segment.FUT,
                          "bad", "large", 0.1, "ref", HASH)
    with pytest.raises(InstrumentCostRuleError, match="cannot overlap"):
        InstrumentCostRuleBook((rule(), rule()))


def test_volume_must_belong_to_the_requested_trade_date():
    with pytest.raises(InstrumentCostRuleError, match="date, side and positive turnover"):
        # A prior-session average must not be mislabeled as current-session observed volume.
        InstrumentCostRuleBook((rule(),)).assess_order(
            instrument_id="NSE:INFY", category=InstrumentCategory.CASH_EQUITY,
            trade_date=DAY, quantity=10, turnover_inr=1000, side=Side.BUY,
            volume_session_date=date(2026, 11, 26), volume_available_at=DECISION,
            decision_at=DECISION, observed_volume=1000, volume_evidence_sha256=HASH,
            schedules=CostScheduleBook((schedule(),)))
