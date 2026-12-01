from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_portfolio_marginal import (
    PortfolioExposure, PortfolioMarginalError, PortfolioMarginalStatus,
    PortfolioOutcomeBar, evaluate_portfolio_marginal_value,
)


AS_OF = datetime(2024, 12, 31, tzinfo=UTC)


def _outcomes(*, combined_gross: float = 0.02, combined_costs: float = 0.002):
    return tuple(PortfolioOutcomeBar(AS_OF + timedelta(days=i + 1), 0.01, 0.001,
        combined_gross, combined_costs) for i in range(40))


def _evaluate(outcomes=None, **kwargs):
    exposures = kwargs.pop("existing_accepted_exposures", (
        PortfolioExposure("NSE:A", 0.4, True), PortfolioExposure("NSE:B", 0.3, True),
    ))
    minimum_observations = kwargs.pop("minimum_observations", 30)
    return evaluate_portfolio_marginal_value(
        existing_accepted_exposures=exposures,
        candidate_exposure=PortfolioExposure("NSE:C", 0.2, False),
        outcomes=outcomes or _outcomes(), as_of=AS_OF,
        candidate_manifest_sha256="a" * 64, existing_book_sha256="b" * 64,
        outcome_manifest_sha256="c" * 64, cost_model_sha256="d" * 64,
        evaluation_protocol_sha256="e" * 64, risk_aversion=2.0,
        minimum_observations=minimum_observations, **kwargs,
    )


def test_candidate_value_is_measured_incrementally_against_accepted_book():
    report = _evaluate()
    assert report.status is PortfolioMarginalStatus.INCREMENTAL_VALUE
    assert report.accepted_exposure_ids == ("NSE:A", "NSE:B")
    assert report.marginal_mean_net_return == pytest.approx(0.009)
    assert report.combined_mean_net_return == pytest.approx(0.018)
    assert report.combined_mean_net_return < 0.02  # reported net of the full cost bill
    assert report.verify_hash()


def test_no_incremental_utility_and_risk_breach_are_distinct_results():
    no_gain = _evaluate(_outcomes(combined_gross=0.01, combined_costs=0.001))
    assert no_gain.status is PortfolioMarginalStatus.NO_INCREMENTAL_VALUE
    risk_breach = _evaluate(_outcomes(combined_gross=-0.1, combined_costs=0.0))
    assert risk_breach.status is PortfolioMarginalStatus.RISK_LIMIT_BREACH


def test_candidate_requires_accepted_base_unique_ids_and_frozen_cutoff():
    with pytest.raises(PortfolioMarginalError, match="already accepted"):
        _evaluate(existing_accepted_exposures=(PortfolioExposure("NSE:A", 0.4, False),))
    with pytest.raises(PortfolioMarginalError, match="identities must be unique"):
        _evaluate(existing_accepted_exposures=(PortfolioExposure("NSE:C", 0.4, True),))
    with pytest.raises(PortfolioMarginalError, match="frozen decision cutoff"):
        _evaluate(tuple(replace(row, at=AS_OF) if index == 0 else row
                        for index, row in enumerate(_outcomes())))


def test_exposure_and_sample_risk_limits_fail_closed():
    with pytest.raises(PortfolioMarginalError, match="gross exposure limit"):
        _evaluate(maximum_gross_exposure=0.8)
    short = _evaluate(_outcomes()[:12], minimum_observations=30)
    assert short.status is PortfolioMarginalStatus.INCONCLUSIVE
