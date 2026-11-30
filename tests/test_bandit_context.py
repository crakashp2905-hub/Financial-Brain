from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.learning.bandit_context import (
    CONTEXT_DIMENSIONS, BanditContext, BanditContextError,
)
from financial_brain.learning.pomdp import DataHealth


NOW = datetime(2026, 11, 30, 5, tzinfo=timezone.utc)


def context(*, observed_at=NOW, health=DataHealth.HEALTHY, bindings=None):
    evidence = tuple(EvidenceRef(
        f"evidence-{dimension}", format(index, "x") * 64, NOW, f"source-{dimension}",
    ) for index, dimension in enumerate(sorted(CONTEXT_DIMENSIONS)))
    return BanditContext(
        "decision-1", observed_at, "TRENDING_UP", 0.75, Decimal("24"), Decimal("11"),
        "1" * 64, Decimal("8"), 42.0, "2" * 64, Decimal("3"), 0.9,
        Decimal("6"), "3" * 64, 0.5, 0.4, 0.12, "4" * 64, health, 0.02,
        evidence,
        bindings or {dimension: f"evidence-{dimension}" for dimension in CONTEXT_DIMENSIONS},
    )


def test_context_binds_every_required_dimension_and_has_stable_feature_schema():
    first = context()
    second = context()
    assert set(first.dimension_evidence_ids) == CONTEXT_DIMENSIONS
    assert set(first.numeric_features) >= {
        "forecast_net_alpha_bps", "strategy_quality_lcb_bps", "cost_estimate_bps",
        "portfolio_drawdown_fraction", "data_health_healthy",
    }
    assert "regime_id" not in first.numeric_features
    assert first.context_sha256 == second.context_sha256


def test_context_rejects_future_evidence_and_missing_dimension_bindings():
    with pytest.raises(BanditContextError, match="unavailable"):
        context(observed_at=NOW - timedelta(minutes=1))
    incomplete = {dimension: f"evidence-{dimension}" for dimension in CONTEXT_DIMENSIONS}
    incomplete.pop("costs")
    with pytest.raises(BanditContextError, match="each context dimension"):
        context(bindings=incomplete)


def test_context_rejects_invalid_numeric_health_and_unknown_evidence():
    with pytest.raises(BanditContextError, match=r"\[0, 1\]"):
        BanditContext(
            "d", NOW, "RANGE", 1.1, Decimal(1), Decimal(1), "1" * 64,
            Decimal(1), 2.0, "2" * 64, Decimal(1), 0.5, Decimal(1), "3" * 64,
            0.5, 0.5, 0.1, "4" * 64, DataHealth.HEALTHY, 0.0,
            (EvidenceRef("e", "a" * 64, NOW, "src"),),
            {dimension: "e" for dimension in CONTEXT_DIMENSIONS},
        )
    bad = {dimension: "e" for dimension in CONTEXT_DIMENSIONS}
    bad["costs"] = "missing"
    with pytest.raises(BanditContextError, match="unknown evidence"):
        BanditContext(
            "d", NOW, "RANGE", 0.5, Decimal(1), Decimal(1), "1" * 64,
            Decimal(1), 2.0, "2" * 64, Decimal(1), 0.5, Decimal(1), "3" * 64,
            0.5, 0.5, 0.1, "4" * 64, DataHealth.DEGRADED, 0.0,
            (EvidenceRef("e", "a" * 64, NOW, "src"),), bad,
        )
