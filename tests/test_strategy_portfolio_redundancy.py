from datetime import UTC, datetime, timedelta
from dataclasses import replace

import numpy as np
import pytest

from financial_brain.research.strategy_portfolio_redundancy import (
    PortfolioRedundancyError, StrategyReturnPoint, compare_portfolio_alpha_redundancy,
)


def _pair(*, duplicate_alpha: bool):
    rng = np.random.default_rng(412)
    market = rng.normal(0, 0.01, 120)
    sector = rng.normal(0, 0.01, 120)
    turnover_a = rng.uniform(0.1, 0.9, 120)
    turnover_b = rng.uniform(0.1, 0.9, 120)
    signal_a = rng.normal(0, 0.01, 120)
    signal_b = signal_a * 0.95 + rng.normal(0, 0.0001, 120) if duplicate_alpha \
        else rng.normal(0, 0.01, 120)
    start = datetime(2024, 1, 1, tzinfo=UTC)
    candidate, accepted = [], []
    for i in range(120):
        at = start + timedelta(days=i)
        m, s, ta, tb = market[i], sector[i], turnover_a[i], turnover_b[i]
        candidate.append(StrategyReturnPoint(at, at + timedelta(days=1),
            3.0 * m + 2.5 * s + 0.05 * ta + signal_a[i], ta, m, s))
        accepted.append(StrategyReturnPoint(at, at + timedelta(days=1),
            3.0 * m + 2.5 * s + 0.05 * tb + signal_b[i], tb, m, s))
    return tuple(candidate), tuple(accepted), start + timedelta(days=121)


def _compare(candidate, accepted, cutoff):
    return compare_portfolio_alpha_redundancy(
        candidate_id="candidate-1", accepted_strategy_id="accepted-1",
        candidate=candidate, accepted=accepted, decision_cutoff=cutoff,
        candidate_run_sha256="a" * 64, accepted_run_sha256="b" * 64,
        factor_manifest_sha256="c" * 64, cost_model_sha256="d" * 64,
        minimum_observations=30,
    )


def test_turnover_adjusted_residuals_identify_duplicate_alpha_and_common_exposure():
    candidate, accepted, cutoff = _pair(duplicate_alpha=True)
    report = _compare(candidate, accepted, cutoff)
    assert report.alpha_duplicate
    assert report.shared_factor_overlap
    assert report.turnover_adjusted_residual_correlation > 0.95
    assert report.common_market_and_sector_exposure
    assert report.verify_hash()


def test_common_factor_overlap_is_reported_separately_from_duplicate_residual_alpha():
    candidate, accepted, cutoff = _pair(duplicate_alpha=False)
    report = _compare(candidate, accepted, cutoff)
    assert report.common_market_and_sector_exposure
    assert report.shared_factor_overlap
    assert not report.alpha_duplicate
    assert abs(report.turnover_adjusted_residual_correlation) < 0.3


def test_exact_period_alignment_net_returns_and_cutoff_are_required():
    candidate, accepted, cutoff = _pair(duplicate_alpha=False)
    with pytest.raises(PortfolioRedundancyError, match="exact matched periods"):
        _compare(candidate, (replace(accepted[0], decision_at=accepted[0].decision_at
                                    + timedelta(seconds=1)), *accepted[1:]), cutoff)
    with pytest.raises(PortfolioRedundancyError, match="audit cutoff"):
        _compare(candidate, accepted, cutoff - timedelta(days=2))
