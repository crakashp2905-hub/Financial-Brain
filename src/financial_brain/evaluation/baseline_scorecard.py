"""One-series, cost-reconciled financial scorecard for baseline comparisons."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping


class BaselineScorecardError(ValueError):
    """Invalid baseline scorecard inputs or incompatible measurements."""


@dataclass(frozen=True, slots=True)
class DailyBaselineMetrics:
    session: str
    gross_return_bps: Decimal
    cost_bps: Decimal
    net_return_bps: Decimal
    turnover_fraction: Decimal
    invested: bool
    factor_exposures: Mapping[str, float]

    def __post_init__(self) -> None:
        if not isinstance(self.session, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.session) is None:
            raise BaselineScorecardError("session must be an ISO calendar date")
        for name in ("gross_return_bps", "cost_bps", "net_return_bps", "turnover_fraction"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise BaselineScorecardError(f"{name} must be a finite Decimal")
        if self.cost_bps < 0 or self.turnover_fraction < 0:
            raise BaselineScorecardError("cost and turnover cannot be negative")
        if self.gross_return_bps - self.cost_bps != self.net_return_bps:
            raise BaselineScorecardError("gross return less measured costs must equal net return")
        if self.net_return_bps <= Decimal("-10000"):
            raise BaselineScorecardError("net return must remain above -100%")
        if type(self.invested) is not bool:
            raise BaselineScorecardError("invested must be a boolean observation")
        if not isinstance(self.factor_exposures, Mapping) or not self.factor_exposures:
            raise BaselineScorecardError("daily factor exposures are required")
        if any(not isinstance(key, str) or not key.strip()
               or isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for key, value in self.factor_exposures.items()):
            raise BaselineScorecardError("factor exposures must have named finite values")
        object.__setattr__(self, "factor_exposures",
                           MappingProxyType(dict(sorted(self.factor_exposures.items()))))


@dataclass(frozen=True, slots=True)
class BaselineScorecard:
    baseline_id: str
    sessions: int
    annualization_periods: int
    annualized_turnover: Decimal
    cumulative_cost_drag_bps: Decimal
    annualized_cost_drag_bps: Decimal
    max_drawdown_fraction: Decimal
    downside_cvar_5_bps: Decimal
    time_invested_fraction: Decimal
    mean_factor_exposures: Mapping[str, float]
    source_sha256: str
    report_sha256: str


def build_baseline_scorecard(
    baseline_id: str, observations: tuple[DailyBaselineMetrics, ...], *,
    source_sha256: str, annualization_periods: int = 252,
) -> BaselineScorecard:
    """Calculate turnover, cost drag, drawdown, downside CVaR, factors and invested time."""
    if not isinstance(baseline_id, str) or not baseline_id.strip():
        raise BaselineScorecardError("baseline_id is required")
    if not isinstance(source_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", source_sha256) is None:
        raise BaselineScorecardError("source_sha256 must be a lowercase SHA-256 digest")
    if type(annualization_periods) is not int or annualization_periods < 1:
        raise BaselineScorecardError("annualization_periods must be a positive integer")
    if len(observations) < 20:
        raise BaselineScorecardError("at least 20 dated sessions are required for scorecard tails")
    sessions = [row.session for row in observations]
    if sessions != sorted(set(sessions)):
        raise BaselineScorecardError("sessions must be unique and chronological")
    factor_sets = {tuple(row.factor_exposures) for row in observations}
    if len(factor_sets) != 1:
        raise BaselineScorecardError("factor exposure coverage must be identical on every session")

    count = Decimal(len(observations))
    annualized_turnover = (sum((row.turnover_fraction for row in observations), Decimal(0))
                           * Decimal(annualization_periods) / count)
    cumulative_cost = sum((row.cost_bps for row in observations), Decimal(0))
    annualized_cost = cumulative_cost * Decimal(annualization_periods) / count
    wealth = Decimal(1)
    high_water = Decimal(1)
    maximum_drawdown = Decimal(0)
    for row in observations:
        wealth *= Decimal(1) + row.net_return_bps / Decimal(10000)
        high_water = max(high_water, wealth)
        if high_water > 0:
            maximum_drawdown = max(maximum_drawdown, (high_water - wealth) / high_water)
    ordered_returns = sorted(row.net_return_bps for row in observations)
    tail_size = max(1, math.ceil(len(ordered_returns) * 0.05))
    cvar = sum(ordered_returns[:tail_size], Decimal(0)) / Decimal(tail_size)
    invested_fraction = Decimal(sum(row.invested for row in observations)) / count
    factors = {
        key: sum(float(row.factor_exposures[key]) for row in observations) / len(observations)
        for key in next(iter(factor_sets))
    }
    payload = {
        "baseline_id": baseline_id, "source_sha256": source_sha256,
        "sessions": sessions, "annualization_periods": annualization_periods,
        "annualized_turnover": str(annualized_turnover),
        "cumulative_cost_drag_bps": str(cumulative_cost),
        "annualized_cost_drag_bps": str(annualized_cost),
        "max_drawdown_fraction": str(maximum_drawdown), "downside_cvar_5_bps": str(cvar),
        "time_invested_fraction": str(invested_fraction), "mean_factor_exposures": factors,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode("utf-8")).hexdigest()
    return BaselineScorecard(
        baseline_id, len(observations), annualization_periods, annualized_turnover,
        cumulative_cost, annualized_cost, maximum_drawdown, cvar, invested_fraction,
        MappingProxyType(factors), source_sha256, digest,
    )


__all__ = ["BaselineScorecard", "BaselineScorecardError", "DailyBaselineMetrics",
           "build_baseline_scorecard"]
