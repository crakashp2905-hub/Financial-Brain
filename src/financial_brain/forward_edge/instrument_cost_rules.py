"""Point-in-time Indian transaction-cost resolution by actual instrument category."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from types import MappingProxyType
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from financial_brain.costs.india import Segment, Side
from financial_brain.forward_edge.cost_schedule import CostScheduleBook


class InstrumentCostRuleError(ValueError):
    """No unique, supported point-in-time instrument cost rule exists."""


class InstrumentCategory(StrEnum):
    CASH_EQUITY = "CASH_EQUITY"
    ETF = "ETF"
    INDEX_FUTURE = "INDEX_FUTURE"
    STOCK_FUTURE = "STOCK_FUTURE"
    INDEX_OPTION = "INDEX_OPTION"
    STOCK_OPTION = "STOCK_OPTION"


_CATEGORY_SEGMENTS = {
    InstrumentCategory.CASH_EQUITY: {Segment.DELIVERY, Segment.INTRADAY},
    InstrumentCategory.ETF: {Segment.DELIVERY, Segment.INTRADAY},
    InstrumentCategory.INDEX_FUTURE: {Segment.FUT},
    InstrumentCategory.STOCK_FUTURE: {Segment.FUT},
    InstrumentCategory.INDEX_OPTION: {Segment.OPT},
    InstrumentCategory.STOCK_OPTION: {Segment.OPT},
}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class InstrumentCostRule:
    category: InstrumentCategory
    effective_from: date
    effective_to: date | None
    segment: Segment
    schedule_id: str
    liquidity_bucket: str
    maximum_participation_fraction: float
    source_reference: str
    source_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.category, InstrumentCategory) or not isinstance(self.segment, Segment):
            raise InstrumentCostRuleError("category and segment must use closed enums")
        if (not isinstance(self.effective_from, date)
                or (self.effective_to is not None and self.effective_to < self.effective_from)):
            raise InstrumentCostRuleError("effective date range is invalid")
        if self.segment not in _CATEGORY_SEGMENTS[self.category]:
            raise InstrumentCostRuleError("instrument category and transaction segment are incompatible")
        if not all(isinstance(value, str) and value.strip() for value in
                   (self.schedule_id, self.liquidity_bucket, self.source_reference)):
            raise InstrumentCostRuleError("schedule, liquidity bucket and source reference are required")
        if (isinstance(self.maximum_participation_fraction, bool)
                or not isinstance(self.maximum_participation_fraction, (int, float))
                or not 0 < self.maximum_participation_fraction <= 1):
            raise InstrumentCostRuleError("maximum participation must be in (0, 1]")
        if not _SHA256.fullmatch(self.source_sha256):
            raise InstrumentCostRuleError("rule source hash must be lowercase SHA-256")

    def digest(self) -> str:
        body = {"category": self.category.value, "effective_from": self.effective_from.isoformat(),
                "effective_to": self.effective_to.isoformat() if self.effective_to else None,
                "segment": self.segment.value, "schedule_id": self.schedule_id,
                "liquidity_bucket": self.liquidity_bucket,
                "maximum_participation_fraction": self.maximum_participation_fraction,
                "source_reference": self.source_reference, "source_sha256": self.source_sha256}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                        allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PointInTimeTradeCost:
    instrument_id: str
    category: InstrumentCategory
    trade_date: date
    quantity: int
    observed_volume: int
    participation_fraction: float
    fee_components: Mapping[str, Any]
    schedule_sha256: str
    category_rule_sha256: str
    volume_evidence_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "fee_components", MappingProxyType(dict(self.fee_components)))

    def as_dict(self) -> dict[str, Any]:
        return {"instrument_id": self.instrument_id, "category": self.category.value,
                "trade_date": self.trade_date.isoformat(), "quantity": self.quantity,
                "observed_volume": self.observed_volume,
                "participation_fraction": self.participation_fraction,
                "fee_components": dict(self.fee_components), "schedule_sha256": self.schedule_sha256,
                "category_rule_sha256": self.category_rule_sha256,
                "volume_evidence_sha256": self.volume_evidence_sha256}


class InstrumentCostRuleBook:
    """Resolve effective category rules and existing fee/tax/impact schedules without fallback."""

    def __init__(self, rules: tuple[InstrumentCostRule, ...] = ()) -> None:
        self._rules: list[InstrumentCostRule] = []
        for rule in rules:
            self.register(rule)

    def register(self, rule: InstrumentCostRule) -> str:
        if not isinstance(rule, InstrumentCostRule):
            raise InstrumentCostRuleError("typed instrument cost rule required")
        for prior in self._rules:
            if prior.category is rule.category:
                prior_end, new_end = prior.effective_to or date.max, rule.effective_to or date.max
                if max(prior.effective_from, rule.effective_from) <= min(prior_end, new_end):
                    raise InstrumentCostRuleError("effective category cost rules cannot overlap")
        self._rules.append(rule)
        return rule.digest()

    def resolve(self, *, category: InstrumentCategory, day: date) -> InstrumentCostRule:
        matches = [rule for rule in self._rules if rule.category is category
                   and rule.effective_from <= day
                   and (rule.effective_to is None or day <= rule.effective_to)]
        if len(matches) != 1:
            raise InstrumentCostRuleError("no unique category rule is effective for this trade date")
        return matches[0]

    def assess_order(
        self, *, instrument_id: str, category: InstrumentCategory, trade_date: date,
        quantity: int, turnover_inr: float, side: Side, volume_session_date: date,
        volume_available_at: datetime,
        decision_at: datetime, observed_volume: int, volume_evidence_sha256: str,
        schedules: CostScheduleBook,
    ) -> PointInTimeTradeCost:
        if not instrument_id.strip() or type(quantity) is not int or quantity <= 0:
            raise InstrumentCostRuleError("instrument and positive whole-unit quantity are required")
        if (not isinstance(category, InstrumentCategory) or not isinstance(side, Side)
                or type(trade_date) is not date or volume_session_date != trade_date
                or isinstance(turnover_inr, bool) or not isinstance(turnover_inr, (int, float))
                or not isfinite(turnover_inr) or turnover_inr <= 0):
            raise InstrumentCostRuleError("trade category, date, side and positive turnover are invalid")
        if type(observed_volume) is not int or observed_volume <= 0:
            raise InstrumentCostRuleError("observed same-session volume must be positive whole units")
        if (volume_available_at.tzinfo is None or volume_available_at.utcoffset() is None
                or decision_at.tzinfo is None or decision_at.utcoffset() is None
                or volume_available_at > decision_at):
            raise InstrumentCostRuleError("volume evidence must be timezone-aware and available by decision")
        if not _SHA256.fullmatch(volume_evidence_sha256):
            raise InstrumentCostRuleError("volume evidence needs a lowercase SHA-256")
        if not isinstance(schedules, CostScheduleBook):
            raise InstrumentCostRuleError("existing effective-dated CostScheduleBook required")
        rule = self.resolve(category=category, day=trade_date)
        participation = quantity / observed_volume
        if participation > rule.maximum_participation_fraction:
            raise InstrumentCostRuleError("order exceeds the effective instrument-category participation cap")
        schedule = schedules.resolve(schedule_id=rule.schedule_id, segment=rule.segment, day=trade_date)
        fees = schedule.one_way(day=trade_date, turnover=turnover_inr, side=side,
                                bucket=rule.liquidity_bucket, include_impact=True)
        return PointInTimeTradeCost(
            instrument_id=instrument_id, category=category, trade_date=trade_date,
            quantity=quantity, observed_volume=observed_volume,
            participation_fraction=participation, fee_components=fees,
            schedule_sha256=schedule.digest(), category_rule_sha256=rule.digest(),
            volume_evidence_sha256=volume_evidence_sha256,
        )


__all__ = ["InstrumentCategory", "InstrumentCostRule", "InstrumentCostRuleBook",
           "InstrumentCostRuleError", "PointInTimeTradeCost"]
