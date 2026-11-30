"""Point-in-time, evidence-bound context contract for financial bandit policies."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.learning.pomdp import DataHealth


class BanditContextError(ValueError):
    """Bandit context is incomplete, invalid, or uses unavailable evidence."""


CONTEXT_DIMENSIONS = frozenset({
    "regime", "forecast", "strategy_quality", "liquidity", "costs", "portfolio",
    "data_health",
})


def _aware(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise BanditContextError("observed_at_utc must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, field: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise BanditContextError(f"{field} must be a lowercase SHA-256 digest")


def _decimal(value: Decimal, field: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise BanditContextError(f"{field} must be a finite Decimal")
    return value


@dataclass(frozen=True, slots=True)
class BanditContext:
    """Frozen predecision context; it contains no post-action or future outcomes."""

    decision_id: str
    observed_at_utc: datetime
    regime_id: str
    regime_probability: float
    forecast_net_alpha_bps: Decimal
    forecast_uncertainty_bps: Decimal
    forecast_model_sha256: str
    strategy_quality_lcb_bps: Decimal
    strategy_quality_effective_n: float
    strategy_quality_sha256: str
    liquidity_spread_bps: Decimal
    depth_coverage_fraction: float
    cost_estimate_bps: Decimal
    cost_schedule_sha256: str
    portfolio_gross_exposure_fraction: float
    portfolio_cash_fraction: float
    portfolio_drawdown_fraction: float
    portfolio_snapshot_sha256: str
    data_health: DataHealth
    missing_feature_fraction: float
    evidence: tuple[EvidenceRef, ...]
    dimension_evidence_ids: Mapping[str, str]

    def __post_init__(self) -> None:
        if not isinstance(self.decision_id, str) or not self.decision_id.strip():
            raise BanditContextError("decision_id is required")
        observed = _aware(self.observed_at_utc)
        object.__setattr__(self, "observed_at_utc", observed)
        if not isinstance(self.regime_id, str) or not self.regime_id.strip():
            raise BanditContextError("predecision regime ID is required")
        _decimal(self.forecast_net_alpha_bps, "forecast_net_alpha_bps")
        _decimal(self.forecast_uncertainty_bps, "forecast_uncertainty_bps")
        _decimal(self.strategy_quality_lcb_bps, "strategy_quality_lcb_bps")
        _decimal(self.liquidity_spread_bps, "liquidity_spread_bps")
        _decimal(self.cost_estimate_bps, "cost_estimate_bps")
        if any(value < 0 for value in (self.forecast_uncertainty_bps,
                                       self.liquidity_spread_bps, self.cost_estimate_bps)):
            raise BanditContextError("uncertainty, spread and cost estimates cannot be negative")
        for value, name in (
            (self.regime_probability, "regime_probability"),
            (self.depth_coverage_fraction, "depth_coverage_fraction"),
            (self.portfolio_gross_exposure_fraction, "portfolio_gross_exposure_fraction"),
            (self.portfolio_cash_fraction, "portfolio_cash_fraction"),
            (self.portfolio_drawdown_fraction, "portfolio_drawdown_fraction"),
            (self.missing_feature_fraction, "missing_feature_fraction"),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or not 0 <= value <= 1:
                raise BanditContextError(f"{name} must be in [0, 1]")
        if (isinstance(self.strategy_quality_effective_n, bool)
                or not isinstance(self.strategy_quality_effective_n, (int, float))
                or not math.isfinite(self.strategy_quality_effective_n)
                or self.strategy_quality_effective_n < 0):
            raise BanditContextError("strategy_quality_effective_n must be finite and nonnegative")
        if not isinstance(self.data_health, DataHealth):
            raise BanditContextError("data_health must use the closed DataHealth enum")
        for name in ("forecast_model_sha256", "strategy_quality_sha256",
                     "cost_schedule_sha256", "portfolio_snapshot_sha256"):
            _sha(getattr(self, name), name)
        if (not isinstance(self.evidence, tuple) or not self.evidence
                or any(not isinstance(row, EvidenceRef) for row in self.evidence)):
            raise BanditContextError("context requires typed point-in-time evidence")
        evidence_by_id = {row.evidence_id: row for row in self.evidence}
        if len(evidence_by_id) != len(self.evidence):
            raise BanditContextError("context evidence IDs must be unique")
        if any(row.available_at_utc > observed for row in self.evidence):
            raise BanditContextError("context cites evidence unavailable at decision time")
        if (not isinstance(self.dimension_evidence_ids, Mapping)
                or set(self.dimension_evidence_ids) != CONTEXT_DIMENSIONS):
            raise BanditContextError("each context dimension needs an evidence reference")
        bindings = dict(self.dimension_evidence_ids)
        if any(not isinstance(value, str) or not value.strip() for value in bindings.values()):
            raise BanditContextError("context dimension evidence IDs must be nonempty strings")
        if any(evidence_id not in evidence_by_id for evidence_id in bindings.values()):
            raise BanditContextError("context dimension references unknown evidence")
        object.__setattr__(self, "dimension_evidence_ids",
                           MappingProxyType(dict(sorted(bindings.items()))))

    @property
    def numeric_features(self) -> Mapping[str, float]:
        """Named numeric context; regime remains a categorical feature, never an ordinal code."""
        values = {
            "regime_probability": float(self.regime_probability),
            "forecast_net_alpha_bps": float(self.forecast_net_alpha_bps),
            "forecast_uncertainty_bps": float(self.forecast_uncertainty_bps),
            "strategy_quality_lcb_bps": float(self.strategy_quality_lcb_bps),
            "strategy_quality_effective_n": float(self.strategy_quality_effective_n),
            "liquidity_spread_bps": float(self.liquidity_spread_bps),
            "depth_coverage_fraction": float(self.depth_coverage_fraction),
            "cost_estimate_bps": float(self.cost_estimate_bps),
            "portfolio_gross_exposure_fraction": float(self.portfolio_gross_exposure_fraction),
            "portfolio_cash_fraction": float(self.portfolio_cash_fraction),
            "portfolio_drawdown_fraction": float(self.portfolio_drawdown_fraction),
            "missing_feature_fraction": float(self.missing_feature_fraction),
            "data_health_healthy": float(self.data_health is DataHealth.HEALTHY),
            "data_health_degraded": float(self.data_health is DataHealth.DEGRADED),
        }
        if any(not math.isfinite(value) for value in values.values()):
            raise BanditContextError("numeric context contains a value outside finite float range")
        return MappingProxyType(values)

    @property
    def context_sha256(self) -> str:
        payload = {
            "decision_id": self.decision_id, "observed_at_utc": self.observed_at_utc.isoformat(),
            "regime_id": self.regime_id, "numeric_features": dict(self.numeric_features),
            "forecast_model_sha256": self.forecast_model_sha256,
            "strategy_quality_sha256": self.strategy_quality_sha256,
            "cost_schedule_sha256": self.cost_schedule_sha256,
            "portfolio_snapshot_sha256": self.portfolio_snapshot_sha256,
            "data_health": self.data_health.value,
            "evidence": [{"id": row.evidence_id, "sha256": row.sha256,
                          "available_at_utc": row.available_at_utc.isoformat(),
                          "source_id": row.source_id} for row in self.evidence],
            "dimension_evidence_ids": dict(self.dimension_evidence_ids),
        }
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()


__all__ = ["BanditContext", "BanditContextError", "CONTEXT_DIMENSIONS"]
